"""Preenche o painel criado como asset; execução mantém dependências Python existentes."""
import hashlib
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.chart.data_source import NumData, NumVal, StrData, StrVal
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

from src.model_export import MONEY, _put, _formula, _cache_values
from src.normalization import sap_label

TEMPLATE = Path(__file__).resolve().parents[1] / "data/templates/Painel_Geral_Template.xlsx"


def export_overview(sheets, path, metadata):
    book = load_workbook(TEMPLATE, keep_links=False)
    for sheet in book:
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str) and cell.data_type != "f":
                    cell.value = sap_label(cell.value)
    cache = {}
    for name, frame in sheets.items():
        ws = book[name] if name in book.sheetnames else book.create_sheet(name)
        ws.delete_rows(1, ws.max_row)
        ws.sheet_view.showGridLines = False
        for column, label in enumerate(frame.columns, 1):
            _put(ws, 1, column, label)
            ws.cell(1, column).fill = PatternFill("solid", fgColor="142C49")
            ws.cell(1, column).font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
            ws.column_dimensions[get_column_letter(column)].width = min(55, max(18, len(str(label)) + 3))
        for row, record in enumerate(frame.itertuples(index=False, name=None), 2):
            for column, value in enumerate(record, 1):
                _put(ws, row, column, value)
                cell = ws.cell(row, column)
                cell.font = Font(name="Arial", size=10, color="203650")
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if row % 2 == 0:
                    cell.fill = PatternFill("solid", fgColor="F0F5FA")
                if any(word in str(frame.columns[column-1]) for word in ("Valor", "Dif.", "Movimento", "nominal")):
                    cell.number_format = MONEY
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
    metric = sheets["Métricas"]["Valor"].tolist()
    panel = book["Painel Geral"]
    panel.sheet_view.showGridLines = False
    panel.freeze_panes = "A5"
    for cell, row in (("A7", 2), ("E7", 3), ("I7", 4), ("M7", 5), ("I13", 6), ("I17", 7)):
        _formula(panel, cell, f"='Métricas'!B{row}", metric[row-2], cache)
        panel[cell].number_format = "#,##0" if cell == "M7" else MONEY
    # A variável monetária é a coluna B, não o rótulo do indicador na coluna A.
    for row in range(2, 11):
        book["Métricas"].cell(row, 2).number_format = "#,##0" if row in (5, 8, 9) else MONEY
    period = metadata.get("competence") or "não validado"
    panel["A4"] = f"REVISÃO PENDENTE · Período {period} · Aceite de negócio pendente"
    priorities = sheets["Prioridades"].head(10)
    for row, record in enumerate(priorities.to_dict("records"), 28):
        for column, field in ((1, "NF"), (3, "Motivos"), (7, "Valor Prefeitura"),
                              (10, "Valor SAP"), (13, "Maior valor nominal")):
            value = record[field]
            # Nunca converte ausência de fonte em zero.
            _put(panel, row, column, "n.a." if value is None or (isinstance(value, float) and value != value) else value)
            if column >= 7:
                panel.cell(row, column).number_format = MONEY
            panel.cell(row, column).alignment = Alignment(wrap_text=True, vertical="center",
                                                          horizontal="right" if column >= 7 else "left")
    for chart in panel._charts:
        for series in chart.series:
            if series.val and series.val.numRef:
                series.val.numRef.numCache = NumData(ptCount=len(sheets["Diagnósticos"]),
                    pt=[NumVal(idx=i, v=int(value)) for i, value in enumerate(sheets["Diagnósticos"].iloc[:, 1])])
            if series.cat and series.cat.strRef:
                series.cat.strRef.strCache = StrData(ptCount=len(sheets["Diagnósticos"]),
                    pt=[StrVal(idx=i, v=value) for i, value in enumerate(sheets["Diagnósticos"]["Rótulo gráfico"])])
    panel.sheet_properties.pageSetUpPr.fitToPage = True
    panel.page_setup.orientation = "landscape"
    panel.page_setup.paperSize = panel.PAPERSIZE_A3
    panel.page_setup.fitToWidth = 1
    panel.page_setup.fitToHeight = 1
    panel.print_options.horizontalCentered = True
    panel.print_area = "A1:O43"
    book.calculation = CalcProperties(calcMode="auto", fullCalcOnLoad=True, forceFullCalc=True)
    book.save(path)
    _cache_values(path, cache)
    return {"layout": "painel_geral", "template_sha256": hashlib.sha256(TEMPLATE.read_bytes()).hexdigest(),
            "sheets": {ws.title: ws.max_row for ws in book}, "sheet_rows_kind": "worksheet_rows_including_headers",
            "business_approval": "pending"}

"""Preenche o modelo financeiro com as fontes desta execução, sem dados históricos implícitos."""
from copy import copy
from datetime import datetime
import hashlib
import math
from pathlib import Path
import re
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

import pandas as pd
from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.workbook.properties import CalcProperties

from src.normalization import normalize_nf, normalize_status, valid_nf, sap_label
from src.reconciliation import active_scope

ROOT = Path(__file__).resolve().parents[1]
NA = "n.a."
MONEY = '"R$" #,##0.00;[Red]("R$" #,##0.00);"R$" 0.00'
MONTHS = ("", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro")
PENDING = ["Comparativo anterior não recebido", "Balancete de saldos não recebido: apenas movimento FS10N",
           "Reclassificações não aprovadas automaticamente", "Histórico de canceladas não recebido",
           "Histórico de receita anterior não recebido", "Tributos de cancelamento sem regra aprovada"]


def _key(value):
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    if re.match(r"^stelo\s*-\s*split\b", text.strip()):
        return "stelosplitdepagamento"
    return re.sub(r"[^a-z0-9]", "", text)


def _value(value):
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    return value.item() if hasattr(value, "item") else value


def _put(ws, row, column, value):
    cell = ws.cell(row, column)
    if isinstance(cell, MergedCell):
        return
    cell.value = sap_label(_value(value))
    if isinstance(cell.value, str):
        cell.data_type = "s"


def _formula(ws, address, expression, value, cache):
    cell = ws[address]
    if isinstance(cell, MergedCell):
        return
    cell.value = expression
    cache.setdefault(ws.title, {})[address] = _value(value)


def _notice(ws, address, text):
    cell = ws[address]
    if isinstance(cell, MergedCell):
        raise ValueError(f"Área de aviso incompatível com o modelo: {ws.title}/{address}")
    first = cell.column
    last = max(first, min(first + 7, 10))
    intersects = any(not (merged.max_row < cell.row or merged.min_row > cell.row or
                         merged.max_col < first or merged.min_col > last) for merged in ws.merged_cells.ranges)
    if not intersects:
        ws.merge_cells(start_row=cell.row, end_row=cell.row, start_column=first, end_column=last)
    cell.value = text
    cell.font = Font(name="Calibri", size=9, color="666666", italic=True)
    cell.fill = PatternFill(fill_type=None)
    alignment = copy(cell.alignment)
    alignment.wrap_text = True
    cell.alignment = alignment
    ws.row_dimensions[cell.row].height = 26


def _clear(ws):
    # Limpa também fórmulas externas, comentários, hyperlinks e valores fora das tabelas.
    for row in ws:
        for cell in row:
            if not isinstance(cell, MergedCell):
                cell.value = None
                cell.hyperlink = None
                cell.comment = None


def _headers(ws, row, start=1, end=None):
    return [ws.cell(row, column).value for column in range(start, (end or ws.max_column) + 1)]


def _mapped_frame(frame, headers):
    lookup = {_key(column): column for column in frame.columns}
    aliases = {"idnotafiscal": "identificadornf", "numerprps": "numerorps"}
    output = pd.DataFrame(index=frame.index)
    for index, header in enumerate(headers):
        key = _key(header)
        column = lookup.get(key) or lookup.get(aliases.get(key, ""))
        if not column and key == "numerorps":
            column = lookup.get("numerprps")
        output[index] = frame[column] if column is not None else None
    return output


def _tables(ws, last_row=None):
    for table in ws.tables.values():
        first_col, first_row, last_col, end_row = range_boundaries(table.ref)
        if last_row is not None:
            end_row = max(first_row + 1, last_row)
            table.ref = f"{get_column_letter(first_col)}{first_row}:{get_column_letter(last_col)}{end_row}"
        if table.autoFilter is not None:
            table.autoFilter.ref = table.ref
            table.autoFilter.filterColumn = []
        table.totalsRowShown = False
        table.totalsRowCount = 0
        for offset, column in enumerate(table.tableColumns):
            column.name = str(ws.cell(first_row, first_col + offset).value or f"Coluna{offset + 1}")
            column.calculatedColumnFormula = None
            column.totalsRowFormula = None
            column.totalsRowFunction = None


def _data(ws, frame, headers, header_row=2, start_col=1):
    styles = [copy(ws.cell(header_row + 1, start_col + i)._style) for i in range(len(headers))]
    _clear(ws)
    for index, header in enumerate(headers):
        _put(ws, header_row, start_col + index, header or f"Coluna{index + 1}")
    mapped = _mapped_frame(frame, headers)
    for row_number, row in enumerate(mapped.itertuples(index=False, name=None), header_row + 1):
        for index, value in enumerate(row):
            _put(ws, row_number, start_col + index, value)
            cell = ws.cell(row_number, start_col + index)
            if not isinstance(cell, MergedCell):
                cell._style = copy(styles[index])
    last = header_row + len(mapped)
    if ws.max_row > max(last, header_row + 1):
        ws.delete_rows(max(last, header_row + 1) + 1, ws.max_row - max(last, header_row + 1))
    _tables(ws, last)
    ws.auto_filter.filterColumn = []
    for dimension in ws.row_dimensions.values():
        dimension.hidden = False
    ws.freeze_panes = f"{get_column_letter(start_col)}{header_row + 1}"
    return max(last, header_row + 1)


def _plain(wb, name, frame):
    ws = wb.create_sheet(name)
    for column, label in enumerate(frame.columns, 1):
        _put(ws, 1, column, str(label))
        ws.cell(1, column).fill = PatternFill("solid", fgColor="17365D")
        ws.cell(1, column).font = Font(color="FFFFFF", bold=True)
        ws.column_dimensions[get_column_letter(column)].width = min(50, max(16, len(str(label)) + 3))
    for row_number, row in enumerate(frame.itertuples(index=False, name=None), 2):
        for column, value in enumerate(row, 1):
            _put(ws, row_number, column, value)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    return ws


def _period(sources, metadata):
    requested = metadata.get("competence")
    observed = normalize_nf(sources["ZSD008"]["Período"]).unique().tolist()
    if requested:
        year, month = map(int, requested.split("-"))
        return f"{MONTHS[month]} {year}", f"{month:02d}/{year}"
    if len(observed) == 1 and re.fullmatch(r"\d{4}(0[1-9]|1[0-2])", observed[0]):
        year, month = int(observed[0][:4]), int(observed[0][4:])
        return f"{MONTHS[month]} {year}", f"{month:02d}/{year} (observado; não validado)"
    return "Atual", "Todos os períodos recebidos; recorte não validado"


def _accounts(fs, descriptions):
    if "Conta" not in fs:
        return pd.DataFrame(columns=["Conta", "Descrição", "Movimento", "Anterior", "Diferença", "Variação"])
    keys = normalize_nf(fs["Conta"]).replace({"": "SEM CONTA", "nan": "SEM CONTA"})
    values = fs.groupby(keys, sort=True)["Montante em moeda interna"].sum()
    return pd.DataFrame({"Conta": values.index,
                         "Descrição": [descriptions.get(key, "Conta sem descrição no modelo") for key in values.index],
                         "Movimento": values.values, "Anterior": NA, "Diferença": NA, "Variação": NA})


def _summary(ws, balances, active, label, cache):
    accounts = [(str(ws.cell(row, 2).value), ws.cell(row, 3).value) for row in range(7, 16)]
    template_labels = {address: ws[address].value for address in ("C3", "B6", "C6", "C16", "C17", "C19")}
    _clear(ws)
    for address, text in {**template_labels, "D6": "Movimento FS10N",
                          "E6": "Anterior", "F6": "Variação"}.items():
        ws[address] = text
    ws["D2"] = label if len(label) <= 18 else "Atual"
    ws["E2"] = "Anterior"
    ws["E3"] = NA
    _formula(ws, "D3", "='Controle_Execucao'!B2", float(active["Valor Serviço"].sum()), cache)
    last = max(4, len(balances) + 3)
    movement = dict(zip(balances["Conta"], balances["Movimento"]))
    for row, (account, description) in enumerate(accounts, 7):
        ws.cell(row, 2, account)
        ws.cell(row, 3, description)
        amount = float(movement.get(account, 0)) if len(balances) else NA
        expr = f'=SUMIFS(BALANCETE!$D$4:$D${last},BALANCETE!$B$4:$B${last},B{row})' if len(balances) else '="n.a."'
        _formula(ws, f"D{row}", expr, amount, cache)
        ws.cell(row, 5, NA)
        _formula(ws, f"F{row}", f'=IF(COUNT(D{row}:E{row})=2,IF(D{row}=0,"n.a.",E{row}/D{row}-1),"n.a.")', NA, cache)
    amount = sum(float(movement.get(account, 0)) for account, _ in accounts) if len(balances) else NA
    _formula(ws, "D16", '=IF(COUNT(D7:D15)=9,SUM(D7:D15),"n.a.")', amount, cache)
    _formula(ws, "D17", "=D16", amount, cache)
    ws["E16"] = ws["E17"] = ws["E19"] = NA
    difference = float(active["Valor Serviço"].sum()) + amount if isinstance(amount, (int, float)) else NA
    _formula(ws, "D19", '=IF(COUNT(D3,D17)=2,D3+D17,"n.a.")', difference, cache)
    # Usa a área de observação do próprio modelo, sem acrescentar faixas/páginas.
    cell = ws["C20"]
    cell.value = "Movimento FS10N; comparativo anterior não recebido. Recorte e aceite pendentes."
    cell.font = Font(name="Calibri", size=9, italic=True, color="666666")
    alignment = copy(cell.alignment)
    alignment.wrap_text = True
    alignment.vertical = "center"
    cell.alignment = alignment
    _tables(ws)


def _control(wb, sources, metadata, label):
    active = sources["Prefeitura"][normalize_status(sources["Prefeitura"]["Nf Ativa"]).eq("SIM")]
    frame = pd.DataFrame([
        ["Indicador", "Valor", "Origem"],
        ["Prefeitura ativa — Valor Serviço", float(active["Valor Serviço"].sum()), "Prefeitura desta execução"],
        ["Faturamento SAP recebido", float(sources["ZSD008"]["Valor Bruto"].sum()), "ZSD008 desta execução"],
        ["Período", label, "Parâmetro explícito ou observado no SAP"],
        ["Período validado", "Sim" if metadata.get("period_validated") else "Não", "Validação do CLI"],
        ["Aceite de negócio", "Pendente", "Requer responsável pelo fechamento"],
    ])
    ws = wb.create_sheet("Controle_Execucao")
    for row_number, row in enumerate(frame.itertuples(index=False, name=None), 1):
        for column, value in enumerate(row, 1):
            _put(ws, row_number, column, value)
    for row_number, message in enumerate(PENDING, 9):
        _put(ws, row_number, 1, message)
        _put(ws, row_number, 2, "Pendente")
    for column, width in {"A": 65, "B": 52, "C": 50}.items():
        ws.column_dimensions[column].width = width
    return active


def _cancel_candidates(sources):
    fs = sources["FS10N"]
    types = normalize_status(fs["Tipo de documento"])
    text = fs["Texto"].fillna("").astype(str) if "Texto" in fs else pd.Series("", index=fs.index)
    mask = types.isin(["EF", "DG"]) | (types.eq("DZ") & text.str.contains(r"\bcancel", case=False, regex=True))
    return fs[mask].copy()


def _check(wb, sheets, sources, metadata, label, cache):
    active = _control(wb, sources, metadata, label)
    fs = sources["FS10N"]
    cancelled = sheets["Prefeitura Canceladas"]
    description = {str(wb["SAP x Prefeitura"].cell(row, 2).value): wb["SAP x Prefeitura"].cell(row, 3).value for row in range(7, 16)}
    balances = _accounts(fs, description)
    _summary(wb["SAP x Prefeitura"], balances, active, label, cache)
    for name, frame in [("Prefeitura - Notas emitidas", active), ("Prefeitura - Canceladas", cancelled)]:
        ws = wb[name]
        headers = _headers(ws, 2, end=34)
        last = _data(ws, frame, headers)
        _formula(ws, "V1", f"=SUBTOTAL(9,V3:V{last})", float(frame["Valor Serviço"].sum()), cache)
        _put(ws, 1, 20, "Total Valor Serviço")
    for name, frame in [("Notas emitidas - Razão", sheets["Notas Emitidas Razao"]),
                        ("Estornadas - Razão", sheets["Estornadas Razao"]),
                        ("Nota Débito", fs[normalize_status(fs["Tipo de documento"]).eq("DG")])]:
        ws = wb[name]
        headers = ["Conta", "Data do documento", "Atribuição", "Cód.Razão Especial", "Referência", "Ano/Mês",
                   "Data de lançamento", "Tipo de documento", "Nº documento", "Texto", "Montante em moeda interna", "Centro de lucro", "Empresa"]
        last = _data(ws, frame, headers, start_col=2)
        _put(ws, 1, 10, "Saldo recebido")
        _formula(ws, "K1", f"=SUBTOTAL(9,L3:L{last})", float(frame["Montante em moeda interna"].sum()), cache)
    ws = wb["BALANCETE"]
    _data(ws, balances, ["Conta", "Descrição", "Movimento", "Anterior", "Diferença", "Variação"], header_row=3, start_col=2)
    _notice(ws, "B1", "FS10N: movimento por conta dos registros recebidos. Não é balancete de saldos.")
    ws = wb["Prefeitura completo canceladas"]
    headers = _headers(ws, 1, end=36)
    headers[7] = "Conferência histórica"
    history = cancelled.copy()
    history["mês"] = cancelled["Data NF"] if "Data NF" in cancelled else None
    history["Conferência histórica"] = NA
    _data(ws, history, headers, header_row=1)
    _notice(ws, f"B{len(history) + 4}", "Somente canceladas do arquivo recebido; histórico de outros meses não informado.")
    candidates = _cancel_candidates(sources)
    pref_values = cancelled.groupby(normalize_nf(cancelled["Numero NF"]))["Valor Serviço"].sum().to_dict()
    for name in ("Cancelamento NF", "Cancelamento NFs"):
        ws = wb[name]
        extended = name.endswith("NFs")
        headers = (["Conta", "Data de lançamento", "Tipo de documento", "Nº documento", "Texto", "Nº nota SAP", "Nº nota prefeitura", "Valor SAP", "Valor Prefeitura", "Check", "Situação revisão", "ISS", "PIS", "COFINS"]
                   if extended else ["Conta", "Data de lançamento", "Tipo de documento", "Nº documento", "Texto", "Montante em moeda interna", "NF Referência", "Valor Prefeitura", "Diferença", "Situação revisão", "ISS", "PIS", "COFINS"])
        out = candidates.copy()
        references = normalize_nf(candidates["Referência"])
        valid = valid_nf(candidates["Referência"])
        known = valid & references.isin(pref_values)
        out["Nº nota SAP"] = references.where(valid, NA)
        out["NF Referência"] = references.where(valid, NA)
        out["Nº nota prefeitura"] = references.where(known, NA)
        out["Valor SAP"] = candidates["Montante em moeda interna"]
        out["Valor Prefeitura"] = [pref_values.get(nf, NA) if ok else NA for nf, ok in zip(references, known)]
        out["Check"] = [float(pref_values[nf]) - abs(float(amount)) if ok else NA
                        for nf, ok, amount in zip(references, known, candidates["Montante em moeda interna"])]
        out["Diferença"] = out["Check"]
        out["Situação revisão"] = "Candidato: revisar referência, recorte e situação fiscal"
        for column in ("ISS", "PIS", "COFINS"):
            out[column] = NA
        last = _data(ws, out, headers, start_col=2)
        _notice(ws, f"B{last + 3}", "Candidatos EF/DG e DZ com texto de cancelamento. Sem associação por texto ou cálculo tributário automático.")
    ws = wb["Reclassificações - Ok"]
    headers = _headers(ws, 2, end=14)
    _data(ws, fs.iloc[:0], headers)
    _notice(ws, "A4", "Pendente: os três arquivos não identificam quais reclassificações foram aprovadas. Nenhum ajuste presumido.")
    ws = wb["Sheet1"]
    helper = pd.DataFrame({"NF": normalize_nf(cancelled["Numero NF"]), "Prefixo": "Cancelamento NF "})
    helper["Texto de apoio"] = helper["Prefixo"] + helper["NF"]
    _data(ws, helper, list(helper.columns), header_row=1)
    for name, frame in sheets.items():
        if name not in ("SAP x Prefeitura", "Prefeitura Emitidas", "Notas Emitidas Razao", "Estornadas Razao", "Prefeitura Canceladas", "Cancelamentos"):
            _plain(wb, name, frame)
    _plain(wb, "Resumo_Conciliação", sheets["SAP x Prefeitura"])


def _report(wb, sheets, sources, metadata, month, label, cache):
    sources = dict(sources)
    _, sources["ZSD008"], _, _ = active_scope(sources["Prefeitura"], sources["ZSD008"], "Nº Nota Fiscal")
    active = _control(wb, sources, metadata, label)
    ws = wb["Análise"]
    leaves = [(row, str(ws.cell(row, 2).value), ws.cell(row, 3).value, ws.cell(row, 4).value)
              for row in range(8, 64) if ws.cell(row, 4).value and re.fullmatch(r"\d{10}", str(ws.cell(row, 2).value or ""))]
    subtotal_ranges = [(area.min_row, area.max_row) for area in ws.merged_cells.ranges
                       if area.min_col == area.max_col == 6]
    descriptions = {account: text for _, account, text, _ in leaves}
    balances = _accounts(sources["FS10N"], descriptions)
    _summary(wb["SAP x Prefeitura"], balances, active, label, cache)
    for name in list(wb.sheetnames):
        if name.startswith("Notas Emitidas ") or name.startswith("Setup ") or name.startswith("Contratos Cielo "):
            old = wb[name]
            prefix = "Notas Emitidas" if name.startswith("Notas Emitidas ") else "Setup" if name.startswith("Setup ") else "Contratos Cielo"
            old.title = f"{prefix} {month}"[:31]
            headers = _headers(old, 2, end=17)
            zsd008 = sources["ZSD008"].sort_values(["Nº Nota Fiscal", "Descrição"]).copy()
            if prefix == "Setup":
                zsd008 = zsd008[zsd008["Descrição"].astype(str).str.contains("SETUP", case=False, na=False)]
            elif prefix == "Contratos Cielo":
                zsd008 = zsd008[zsd008["Razão Social"].astype(str).str.contains("CIELO", case=False, na=False)]
            last = _data(old, zsd008, headers)
            _put(old, 1, 1, "Total faturado recebido")
            _formula(old, "C1", f"=SUBTOTAL(9,H3:H{last})", float(zsd008["Valor Bruto"].sum()), cache)
    detail_name = next(name for name in wb.sheetnames if name.startswith("Notas Emitidas "))
    last_zsd008 = max(3, len(sources["ZSD008"]) + 2)
    _clear(ws)
    _put(ws, 1, 5, "Faturamento mapeado")
    for address, text in {"H1": "Anterior", "I1": "Variação MxM", "J1": "Variação MxM",
                          "H2": NA, "I2": "(em R$)", "J2": "(em %)"}.items():
        cell = ws[address]
        if not isinstance(cell, MergedCell):
            cell.value = text
    _notice(ws, "D4", "Mapeamento conta/plataforma do modelo. Comparativo anterior não recebido; revisar produtos sem mapeamento.")
    for row in (7, 18, 27, 37, 62):
        for column, text in {2: "Conta contábil", 3: "Descrição", 4: "Plataforma", 5: "Faturamento recebido",
                             6: "Subtotal faturado", 8: "Anterior", 9: "Variação em R$", 10: "Variação em %"}.items():
            _put(ws, row, column, text)
    amounts = sources["ZSD008"].groupby(sources["ZSD008"]["Descrição"].astype(str).str.strip().str.casefold())["Valor Bruto"].sum().to_dict()
    labels = [str(platform).strip().casefold() for _, _, _, platform in leaves]
    if len(labels) != len(set(labels)):
        raise ValueError("Mapeamento do modelo contém plataforma duplicada; revise antes de publicar.")
    values = {}
    groups = {}
    for row, account, description, platform in leaves:
        _put(ws, row, 2, account)
        _put(ws, row, 3, description)
        _put(ws, row, 4, platform)
        value = float(amounts.get(str(platform).strip().casefold(), 0))
        values[row] = value
        _formula(ws, f"E{row}", f"=SUMIFS('{detail_name}'!$H$3:$H${last_zsd008},'{detail_name}'!$C$3:$C${last_zsd008},D{row})", value, cache)
        _put(ws, row, 8, NA)
        _formula(ws, f"I{row}", f'=IF(COUNT(E{row},H{row})=2,E{row}-H{row},"n.a.")', NA, cache)
        _formula(ws, f"J{row}", f'=IF(COUNT(E{row},H{row})=2,IF(H{row}=0,"n.a.",E{row}/H{row}-1),"n.a.")', NA, cache)
        first, last = next(((start, end) for start, end in subtotal_ranges if start <= row <= end), (row, row))
        groups[first] = last
    for first, last in groups.items():
        _formula(ws, f"F{first}", f"=SUM(E{first}:E{last})", sum(values[row] for row in range(first, last + 1)), cache)
    totals = []
    for first, last, total in ((8, 13, 14), (19, 20, 21), (28, 31, 32), (38, 57, 58), (63, 63, 64)):
        totals.append(total)
        _put(ws, total, 4, "Total Geral")
        value = sum(values[row] for row in range(first, last + 1))
        _formula(ws, f"E{total}", f"=SUM(E{first}:E{last})", value, cache)
        _formula(ws, f"F{total}", f"=SUM(F{first}:F{last})", value, cache)
        _put(ws, total, 8, NA)
        _formula(ws, f"I{total}", f'=IF(COUNT(E{total},H{total})=2,E{total}-H{total},"n.a.")', NA, cache)
        _formula(ws, f"J{total}", f'=IF(COUNT(E{total},H{total})=2,IF(H{total}=0,"n.a.",E{total}/H{total}-1),"n.a.")', NA, cache)
    mapped_total = sum(values.values())
    _formula(ws, "E2", "=SUM(" + ",".join(f"E{row}" for row in totals) + ")", mapped_total, cache)
    _put(ws, 3, 8, NA)
    _put(ws, 3, 10, NA)
    _put(ws, 67, 4, "SAP recebido — todas as plataformas")
    _formula(ws, "E67", "='Controle_Execucao'!B3", float(sources["ZSD008"]["Valor Bruto"].sum()), cache)
    _put(ws, 68, 4, "Valor sem mapeamento no modelo")
    _formula(ws, "E68", "=E67-E2", float(sources["ZSD008"]["Valor Bruto"].sum()) - mapped_total, cache)
    for address in ("E67", "E68"):
        ws[address].number_format = MONEY
    _notice(ws, "B70", "Período exibido é observado quando não solicitado. Sem período validado e aceite, este arquivo não comprova fechamento mensal.")
    unknown = sources["ZSD008"][~sources["ZSD008"]["Descrição"].astype(str).str.strip().str.casefold().isin(labels)]
    _plain(wb, "Produtos_sem_mapeamento", unknown)
    _data(wb["BALANCETE"], balances, ["Conta", "Descrição", "Movimento", "Anterior", "Diferença", "Variação"], header_row=3, start_col=2)
    _notice(wb["BALANCETE"], "B1", "Somente movimento recebido da FS10N. Saldos inicial/final e comparativo não informados.")
    history = wb["ReceitaDetalhadaStelo_2024"]
    kept = {(c.row, c.column): c.value for row in history for c in row if not isinstance(c, MergedCell) and (c.row == 1 or c.column in (2, 3))}
    _clear(history)
    for (row, column), value in kept.items():
        _put(history, row, column, value)
    for row in range(2, 31):
        for column in range(4, 17):
            _put(history, row, column, NA)
    _notice(history, "B33", "Histórico de receita não fornecido. Valores do modelo não foram reutilizados.")
    anti = wb["AntiFraude"]
    dates = [anti.cell(row, 1).value for row in range(2, 14)]
    _clear(anti)
    _put(anti, 1, 1, "Mês do histórico do modelo")
    _put(anti, 1, 2, "Receita histórica não informada")
    for row, date in enumerate(dates, 2):
        _put(anti, row, 1, date)
        _put(anti, row, 2, NA)
    _notice(anti, "D2", "Série histórica não recebida. Não há projeção nem preenchimento por aproximação.")
    for name, frame in sheets.items():
        if name not in ("SAP x Prefeitura", "Notas Emitidas", "Setup", "Contratos Cielo"):
            _plain(wb, name, frame)
    _plain(wb, "Resumo_Conciliação", sheets["SAP x Prefeitura"])


def _cache_values(path, cache):
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    ET.register_namespace("", ns["m"])
    ET.register_namespace("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
    with ZipFile(path) as source:
        book = ET.fromstring(source.read("xl/workbook.xml"))
        rels = {r.attrib["Id"]: r.attrib["Target"] for r in ET.fromstring(source.read("xl/_rels/workbook.xml.rels"))}
        replacements = {}
        for sheet in book.find("m:sheets", ns):
            if sheet.attrib["name"] not in cache:
                continue
            target = rels[sheet.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]]
            member = target.lstrip("/") if target.startswith("/") else "xl/" + target
            document = ET.fromstring(source.read(member))
            for cell in document.findall(".//m:sheetData/m:row/m:c", ns):
                if cell.attrib["r"] not in cache[sheet.attrib["name"]]:
                    continue
                value = cache[sheet.attrib["name"]][cell.attrib["r"]]
                v = cell.find("m:v", ns)
                if v is None:
                    v = ET.SubElement(cell, "{" + ns["m"] + "}v")
                if isinstance(value, (int, float)) and math.isfinite(value):
                    cell.attrib.pop("t", None)
                    v.text = str(value)
                else:
                    cell.attrib["t"] = "str"
                    v.text = str(value if value is not None else NA)
            replacements[member] = ET.tostring(document, encoding="utf-8", xml_declaration=True)
        temporary = path.with_suffix(".cached.xlsx")
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as output:
            for info in source.infolist():
                output.writestr(info, replacements.get(info.filename, source.read(info.filename)))
    temporary.replace(path)


def export_model(sheets, output_path, sources, metadata):
    kind = "Check" if output_path.name.startswith("Check_") else "Report"
    templates = list((ROOT / "data/templates/referencia").glob(f"{kind}*.xlsx"))
    if len(templates) != 1:
        raise ValueError(f"Defina exatamente um modelo {kind} em data/templates/referencia.")
    template = templates[0]
    workbook = load_workbook(template, keep_links=False, data_only=False)
    for sheet in workbook:
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str) and cell.data_type != "f":
                    cell.value = sap_label(cell.value)
    template_states = {sheet: sheet.sheet_state for sheet in workbook}
    # Os modelos acumulavam milhares de nomes de arquivos externos. As fórmulas
    # geradas usam referências internas explícitas, sem depender desses nomes.
    workbook.defined_names.clear()
    for sheet in workbook:
        sheet.defined_names.clear()
    cache = {}
    month, label = _period(sources, metadata)
    try:
        if kind == "Check":
            _check(workbook, sheets, sources, metadata, label, cache)
        else:
            _report(workbook, sheets, sources, metadata, month, label, cache)
        # O resumo visual usa o mesmo recorte fiscal e os mesmos valores dos builders.
        canonical = sheets["SAP x Prefeitura"].set_index("Indicador")["Valor"]
        summary = workbook["SAP x Prefeitura"]
        _put(summary, 3, 3, "Saldo Prefeitura ativa")
        _put(summary, 3, 4, float(canonical["Saldo Prefeitura"]))
        _put(summary, 17, 3, "FS10N RV — NFs ativas" if kind == "Check" else "ZSD008 — NFs ativas")
        _put(summary, 17, 4, -float(canonical["Saldo SAP"]))
        cache.get(summary.title, {}).pop("D3", None)
        cache.get(summary.title, {}).pop("D17", None)
        _put(summary, 19, 3, "Diferença (Prefeitura ativa x SAP)")
        _formula(summary, "D19", "=D3+D17", float(canonical["Diferença"]), cache)
        for sheet in workbook:
            for row in sheet:
                for cell in row:
                    if cell.data_type == "f" and ("[" in cell.value or "#REF!" in cell.value):
                        raise ValueError(f"Referência externa ou quebrada: {sheet.title}/{cell.coordinate}")
            # A apresentação segue as abas e a visibilidade do arquivo recebido.
            # Conciliação/qualidade continuam auditáveis, mas não viram páginas extras.
            sheet.sheet_state = template_states.get(sheet, "hidden")
        summary = workbook["SAP x Prefeitura"]
        summary.print_area = "B1:F23"
        summary.page_setup.orientation = "landscape"
        summary.page_setup.paperSize = summary.PAPERSIZE_A4
        summary.sheet_properties.pageSetUpPr.fitToPage = True
        summary.page_setup.fitToWidth = 1
        summary.page_setup.fitToHeight = 1
        if kind == "Report":
            analysis = workbook["Análise"]
            analysis.print_area = "B1:J68"
            analysis.page_setup.orientation = "landscape"
            analysis.page_setup.paperSize = analysis.PAPERSIZE_A4
            analysis.sheet_properties.pageSetUpPr.fitToPage = True
            analysis.page_setup.fitToWidth = 1
            analysis.page_setup.fitToHeight = 2
        workbook.calculation = CalcProperties(calcId=191029, fullCalcOnLoad=True, forceFullCalc=True, calcMode="auto")
        workbook.active = 0
        for index, sheet in enumerate(workbook):
            sheet.sheet_view.tabSelected = index == 0
        output_path.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(output_path)
        details = {"layout": "modelo", "template": template.name,
                   "template_sha256": hashlib.sha256(template.read_bytes()).hexdigest(),
                   "pending_blocks": PENDING,
                   "sheet_rows_kind": "used_rows_including_headers",
                   "sheets": {sheet.title: sheet.max_row for sheet in workbook},
                   "presentation_contract": "financial_reference_v1",
                   "visible_sheets": [sheet.title for sheet in workbook if sheet.sheet_state == "visible"],
                   "technical_sheets": [sheet.title for sheet in workbook if sheet not in template_states]}
    finally:
        workbook.close()
    _cache_values(output_path, cache)
    return details

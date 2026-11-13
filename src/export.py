"""Publicação de um fechamento completo em diretório exclusivo por execução."""

import hashlib
import json
import tempfile
import time
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Mapping
from uuid import uuid4

import pandas as pd
from src.normalization import sap_label
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

MONEY_FORMAT = '"R$" #,##0.00;[Red]-"R$" #,##0.00'


def export_workbook(sheets: Mapping[str, pd.DataFrame], output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        for name, dataframe in sheets.items():
            dataframe.to_excel(writer, sheet_name=name, index=False, freeze_panes=(1, 0))
            worksheet = writer.sheets[name]
            worksheet.auto_filter.ref = worksheet.dimensions
            worksheet.sheet_view.showGridLines = False
            worksheet.row_dimensions[1].height = 25
            for index, column in enumerate(dataframe.columns, 1):
                header = worksheet.cell(1, index)
                header.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
                header.fill = PatternFill("solid", fgColor="203864")
                sample = dataframe[column].head(100).dropna().astype(str)
                width = max([len(str(column)), *sample.map(len).tolist()], default=12)
                worksheet.column_dimensions[get_column_letter(index)].width = min(48, max(15, width + 2))
                if pd.api.types.is_datetime64_any_dtype(dataframe[column]):
                    number_format = "dd/mm/yyyy"
                elif pd.api.types.is_numeric_dtype(dataframe[column]):
                    text = str(column).casefold()
                    count = text.startswith(("qtd", "quantidade", "linhas", "nfs", "linha origem"))
                    number_format = "#,##0" if count else MONEY_FORMAT if str(column) == "Valor" else "#,##0.00"
                else:
                    continue
                for row in worksheet.iter_rows(min_row=2, min_col=index, max_col=index):
                    row[0].number_format = number_format
            # Resumos de duas colunas misturam contagens e dinheiro: formato por linha.
            if "Unidade" in dataframe and "Valor" in dataframe:
                value_index = dataframe.columns.get_loc("Valor") + 1
                for row_index, unit in enumerate(dataframe["Unidade"], 2):
                    worksheet.cell(row_index, value_index).number_format = "#,##0" if unit == "Quantidade" else MONEY_FORMAT
            if name in {"Controle_Entradas", "Controle das fontes"} and len(sheets) > 1:
                worksheet.sheet_state = "hidden"
        # As saídas são valores calculados em Python; texto de input não vira fórmula.
        for worksheet in writer.sheets.values():
            for row in worksheet.iter_rows():
                for cell in row:
                    if cell.data_type == "f":
                        cell.data_type = "s"
                    if isinstance(cell.value, str):
                        cell.value = sap_label(cell.value)
                        cell.data_type = "s"
    return output_path


def publish_run(
    workbooks: Mapping[str, Mapping[str, pd.DataFrame]], output_dir: Path,
    metadata: dict | None = None,
    *, layout: str = "tabular", layout_sources: dict | None = None,
) -> list[Path]:
    """Prepara todos os arquivos antes de publicar; nunca sobrescreve históricos."""
    for name in workbooks:
        if Path(name).name != name or Path(name).suffix.lower() != ".xlsx":
            raise ValueError(f"Nome de saída inválido: {name}")
    if not workbooks:
        raise ValueError("Nenhum relatório para publicar")
    if layout == "modelo":
        layout = "dados"  # Compatibilidade com o catálogo já instalado no MELLO BOT.
    if layout not in {"dados", "referencia", "tabular"}:
        raise ValueError("Layout inválido")
    if layout in {"dados", "referencia"} and not layout_sources:
        raise ValueError("Fontes da execução ausentes para preparar as abas operacionais")
    metadata = dict(metadata or {})
    if layout == "dados":
        from src.operational import prepare_operational
        workbooks, operational = prepare_operational(workbooks, layout_sources)
        metadata["operational"] = operational
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ_") + uuid4().hex[:12]
    destination = output_dir / run_id
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=output_dir) as staging_name:
        staging = Path(staging_name)
        outputs = {}
        for name, sheets in workbooks.items():
            presentation = {}
            path = staging / name
            if layout == "referencia":
                from src.overview import OUTPUT
                if name == OUTPUT:
                    from src.overview_export import export_overview
                    presentation = export_overview(sheets, path, metadata or {})
                else:
                    from src.model_export import export_model
                    presentation = export_model(sheets, path, layout_sources, metadata or {})
            else:
                export_workbook(sheets, path)
                presentation = {"layout": layout, "presentation_contract": "operational_data_v1" if layout == "dados" else "technical_tables_v1",
                                "visible_sheets": [name for name in sheets if name not in {"Controle_Entradas", "Controle das fontes"}],
                                "sheet_rows_kind": "data_rows_excluding_headers"}
            outputs[name] = {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "sheets": {sheet: len(frame) for sheet, frame in sheets.items()},
                **presentation,
            }
        manifest = {
            "schema_version": 1, "run_id": run_id,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "status": "generated", "business_approval": "pending",
            "runtime": {"pandas": version("pandas"), "openpyxl": version("openpyxl")},
            "inputs_and_rules": metadata or {}, "outputs": outputs,
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        # O diretório inteiro muda de nome no mesmo volume, somente após sucesso.
        delays = (0.1, 0.2, 0.4, 0.8, 1.6, 2.0)
        for attempt in range(len(delays) + 1):
            try:
                staging.rename(destination)
                break
            except PermissionError:
                # Scanners do Windows podem manter handles por alguns instantes.
                # Falha persistente continua abortando, sem pasta parcial publicada.
                if attempt == len(delays):
                    raise
                time.sleep(delays[attempt])
    return [destination / name for name in workbooks]

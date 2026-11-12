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


def export_workbook(sheets: Mapping[str, pd.DataFrame], output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        for name, dataframe in sheets.items():
            dataframe.to_excel(writer, sheet_name=name, index=False)
        # As saídas são valores calculados em Python; texto de input não vira fórmula.
        for worksheet in writer.sheets.values():
            for row in worksheet.iter_rows():
                for cell in row:
                    if cell.data_type == "f":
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
    if layout not in {"modelo", "tabular"}:
        raise ValueError("Layout inválido")
    if layout == "modelo" and not layout_sources:
        raise ValueError("Fontes da execução ausentes para preencher o modelo financeiro")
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
            if layout == "modelo":
                from src.overview import OUTPUT
                if name == OUTPUT:
                    from src.overview_export import export_overview
                    presentation = export_overview(sheets, path, metadata or {})
                else:
                    from src.model_export import export_model
                    presentation = export_model(sheets, path, layout_sources, metadata or {})
            else:
                export_workbook(sheets, path)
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

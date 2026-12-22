"""CLI único para gerar ou inspecionar os relatórios de conciliação."""

import argparse
import hashlib
import json
import os
import logging
from pathlib import Path

import pandas as pd

from src.check import build_check
from src.export import publish_run
from src.ingestion import read_fs10n, read_prefeitura, read_zsd008
from src.normalization import normalize_zsd008, normalize_fs10n, normalize_prefeitura
from src.report import build_report
from src.validation import control_inputs, validate_keys

PROJECT_ROOT = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)


def inspect_inputs(files, competence, date_basis):
    sources = {
        "Prefeitura": normalize_prefeitura(read_prefeitura(files["Prefeitura"])),
        "FS10N": normalize_fs10n(read_fs10n(files["FS10N"])),
        "ZSD008": normalize_zsd008(read_zsd008(files["ZSD008"])),
    }
    control = control_inputs(sources, competence=competence, date_basis=date_basis)
    return sources, control


def build_workbooks(
    prefeitura_file: Path, fs10n_file: Path, zsd008_file: Path, *,
    competence: str | None = None, date_basis: str | None = None,
) -> dict[str, dict[str, pd.DataFrame]]:
    files = {"Prefeitura": Path(prefeitura_file), "FS10N": Path(fs10n_file), "ZSD008": Path(zsd008_file)}
    snapshots = {source: {
        "path": path.name if os.getenv("QUARTETO_PRIVATE") == "1" else str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "bytes": path.stat().st_size,
    } for source, path in files.items()}
    sources, control = inspect_inputs(files, competence, date_basis)
    workbooks = {
        "Check_Faturamento.xlsx": build_check(sources["Prefeitura"], sources["FS10N"]),
        "Report_Faturamento.xlsx": build_report(sources["Prefeitura"], sources["ZSD008"]),
    }
    for source, path in files.items():
        if hashlib.sha256(path.read_bytes()).hexdigest() != snapshots[source]["sha256"]:
            raise ValueError(f"{source}: arquivo alterado durante o processamento; execute novamente")
        for field in ("path", "sha256"):
            control.loc[len(control)] = [source, field, "INFO", snapshots[source][field]]
    code = {str(path.relative_to(PROJECT_ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in [PROJECT_ROOT / "main.py", *sorted((PROJECT_ROOT / "src").glob("*.py"))]}
    control.attrs["execution"] = {
        "sources": snapshots, "competence": competence, "date_basis": date_basis,
        "value_tolerance": 0.01, "code_sha256": code,
        "period_validated": competence is not None,
        "warnings": control.loc[control["Resultado"].eq("AVISO")].to_dict("records"),
    }
    for sheets in workbooks.values():
        sheets["Controle_Entradas"] = control.copy()
        sheets["Controle_Entradas"].attrs["layout_sources"] = sources
    return workbooks


def print_analysis(workbooks: dict[str, dict[str, pd.DataFrame]]) -> None:
    for filename, sheets in workbooks.items():
        print(f"\n{filename}")
        print(sheets["SAP x Prefeitura"].to_string(index=False))
        print("\nLinhas por aba:")
        for name, dataframe in sheets.items():
            print(f"  {name}: {len(dataframe)}")
    unmatched = workbooks["Report_Faturamento.xlsx"]["Nao_Conciliadas"]
    print("\nAusências por origem:")
    print(unmatched.groupby("Tipo Exceção", sort=False).agg(
        NFs=("Tipo Exceção", "size"), Diferenca=("Diferença", "sum")
    ).to_string())
    print("\n20 maiores ausências por valor absoluto:")
    top = unmatched.loc[
        unmatched["Diferença"].abs().sort_values(ascending=False).head(20).index
    ]
    print(top.to_string(index=False))
    zsd008 = workbooks["Report_Faturamento.xlsx"]["Notas Emitidas"]
    for column in ("Razão Social", "Descrição", "Período", "Fatura SAP"):
        print(f"\nSAP por {column} (até 20 grupos):")
        print(zsd008.groupby(column)["Valor Bruto"].sum()
              .sort_values(ascending=False).head(20).to_string())
    control = next(iter(workbooks.values()))["Controle_Entradas"]
    print("\nControle das entradas:")
    print(control.to_string(index=False))


def get_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Conciliação fiscal Prefeitura/SAP FS10N/SAP ZSD008")
    for source in ("prefeitura", "fs10n", "zsd008"):
        parser.add_argument(f"--{source}", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "data/output")
    parser.add_argument("--validar-json", action="store_true",
                        help="Valida as fontes sem conciliar nem publicar e imprime os controles.")
    parser.add_argument("--analisar", action="store_true", help="Inspeciona sem gerar arquivos.")
    parser.add_argument("--layout", choices=("dados", "modelo", "tabular", "referencia"), default="dados",
                        help="dados: insights e abas operacionais; modelo é alias compatível com o Mello; referencia é o visual legado opcional.")
    parser.add_argument("--competencia", help="Mês YYYY-MM a validar, sem descartar registros.")
    parser.add_argument("--criterio-data", choices=("emissao", "competencia"),
                        help="Campo de data usado para validar o mês informado.")
    args = parser.parse_args(argv)
    if args.layout == "modelo":
        args.layout = "dados"
    if bool(args.competencia) != bool(args.criterio_data):
        parser.error("--competencia e --criterio-data devem ser informados juntos")
    for source in ("prefeitura", "fs10n", "zsd008"):
        path = getattr(args, source)
        if not path.is_file():
            parser.error(f"Arquivo de {source} não encontrado: {path}")
    return args


def configure_logging(analyze: bool) -> None:
    handlers = [logging.StreamHandler()]
    if not analyze:
        log_dir = PROJECT_ROOT / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_dir / "reconciliation.log", encoding="utf-8"))
    logging.basicConfig(
        level=logging.INFO, handlers=handlers, force=True,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


def main(argv: list[str] | None = None) -> list[Path]:
    args = get_arguments(argv)
    configure_logging(args.analisar or args.validar_json or os.getenv("QUARTETO_PRIVATE") == "1")
    if args.validar_json:
        files = {"Prefeitura": args.prefeitura, "FS10N": args.fs10n, "ZSD008": args.zsd008}
        try:
            sources, control = inspect_inputs(files, args.competencia, args.criterio_data)
            validate_keys(sources["Prefeitura"], "Numero NF", "Prefeitura")
            validate_keys(sources["ZSD008"], "Nº Nota Fiscal", "ZSD008")
        except ValueError as error:
            print(json.dumps({"error": str(error)[:600]}))
            raise SystemExit(2) from error
        print(json.dumps({"controls": control.to_dict("records")}, default=str))
        return []
    try:
        workbooks = build_workbooks(
            args.prefeitura, args.fs10n, args.zsd008,
            competence=args.competencia, date_basis=args.criterio_data,
        )
        if args.analisar:
            if args.layout == "dados":
                from src.operational import prepare_operational
                sources = next(iter(workbooks.values()))["Controle_Entradas"].attrs["layout_sources"]
                workbooks, _ = prepare_operational(workbooks, sources)
            print_analysis(workbooks)
            return []
        control = next(iter(workbooks.values()))["Controle_Entradas"]
        if args.layout in {"dados", "referencia"}:
            from src.overview import OUTPUT, build_overview
            workbooks[OUTPUT] = build_overview(control.attrs["layout_sources"], workbooks)
        outputs = publish_run(workbooks, args.output_dir, control.attrs["execution"],
                              layout=args.layout, layout_sources=control.attrs.get("layout_sources"))
    except (ValueError, OSError) as error:
        logger.error("Fechamento não publicado: %s", error)
        raise SystemExit(str(error)) from error
    for output in outputs:
        logger.info("Arquivo gerado: %s", output)
    return outputs


if __name__ == "__main__":
    main()

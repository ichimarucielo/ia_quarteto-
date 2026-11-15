"""Regressão histórica recuperável via Git, sem depender dos inputs operacionais."""

import hashlib
import io
import json
import re
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import main
from src.ingestion import read_prefeitura
from src.validation import parse_dates

ROOT = Path(__file__).resolve().parents[1]
IDENTIFIERS = {
    "Numero NF", "Nº Nota Fiscal", "Numero RPS", "Numerp RPS", "N° RPS", "CNPJ",
    "NF Substituida por", "Substituição", "NF Prefeitura", "NF SAP",
}


def fingerprint(frame, historical_names=False):
    frame = frame.reset_index(drop=True).copy()
    for column in IDENTIFIERS.intersection(frame.columns):
        def identifier(value):
            if pd.isna(value) or value == "":
                return ""
            value = re.sub(r"\.0+$", "", str(value).strip())
            return str(int(value)) if value.isdigit() else value
        frame[column] = frame[column].map(identifier)
    # Correção intencional: auxiliar inválido agora fica nulo, e não zero.
    # A diferença é coberta separadamente nos testes de normalização.
    if "Valor Fatura" in frame:
        frame["Valor Fatura"] = frame["Valor Fatura"].fillna(0)
    # O manifesto congelado conserva os rótulos originais; só a nomenclatura mudou.
    # A comparação continua verificando os mesmos valores e a mesma ordem de linhas.
    if historical_names:
        for column in ("Indicador", "Motivo"):
            if column in frame:
                frame[column] = frame[column].map(lambda value: value.replace("SAP", "Billing") if isinstance(value, str) else value)
        if "Tipo Exceção" in frame:
            frame["Tipo Exceção"] = frame["Tipo Exceção"].str.replace("SAP", "BILLING", regex=False)
        frame.columns = [column.replace("SAP", "Billing") for column in frame.columns]
    values = frame.to_json(orient="split", date_format="iso", double_precision=12, force_ascii=False)
    return {"rows": len(frame), "columns": list(frame.columns),
            "sha256": hashlib.sha256(values.encode("utf-8")).hexdigest()}


def restore_inputs(reference, destination):
    paths = []
    for relative, expected in reference["inputs"].items():
        path = Path(destination) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = subprocess.check_output(
            ["git", "show", f'{reference["baseline_commit"]}:{relative}'], cwd=ROOT,
        )
        if hashlib.sha256(data).hexdigest() != expected:
            raise AssertionError(f"Referência histórica incompatível: {relative}")
        path.write_bytes(data)
        paths.append(path)
    return paths


def roundtrip_frame(frame, reference=None):
    reference = frame if reference is None else reference
    frame = frame.reset_index(drop=True).copy()
    frame.attrs = {}
    for column in frame:
        if column in IDENTIFIERS | {"NF", "Referência", "CNPJ Prefeitura", "CNPJ SAP"}:
            def identifier(value):
                if pd.isna(value) or value == "":
                    return ""
                value = re.sub(r"\.0+$", "", str(value).strip())
                return str(int(value)) if value.isdigit() else value
            frame[column] = frame[column].map(identifier)
        elif str(column).startswith("Data "):
            frame[column] = parse_dates(frame[column])
        elif pd.api.types.is_numeric_dtype(reference[column]):
            frame[column] = pd.to_numeric(frame[column].map(
                lambda value: float("nan") if pd.isna(value) or value == "" else value
            ), errors="raise")
        else:
            frame[column] = frame[column].fillna("")
    return frame


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = json.loads((ROOT / "tests/fixtures/baseline_semantic.json").read_text(encoding="utf-8"))
        cls.directory = tempfile.TemporaryDirectory(prefix="test-quarteto-reference-", dir=ROOT)
        cls.addClassCleanup(cls.directory.cleanup)
        cls.inputs = restore_inputs(cls.reference, cls.directory.name)
        with patch("main.read_prefeitura", wraps=read_prefeitura) as reader:
            cls.workbooks = main.build_workbooks(*cls.inputs)
            cls.read_count = reader.call_count

    def arguments(self, *extra):
        return [item for name, path in zip(("prefeitura", "fs10n", "zsd008"), self.inputs)
                for item in (f"--{name}", str(path))] + list(extra)

    def test_prefeitura_is_read_once(self):
        self.assertEqual(self.read_count, 1)

    def test_input_changed_during_processing_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="test-quarteto-race-", dir=ROOT) as directory:
            inputs = restore_inputs(self.reference, directory)
            def change_after_read(path):
                dataframe = read_prefeitura(path)
                with path.open("ab") as stream:
                    stream.write(b"\n")
                return dataframe
            with patch("main.read_prefeitura", side_effect=change_after_read):
                with self.assertRaisesRegex(ValueError, "alterado durante"):
                    main.build_workbooks(*inputs)

    def test_historical_source_rows_and_check_values_are_preserved(self):
        for filename, expected in self.reference["workbooks"].items():
            sheets = self.workbooks[filename]
            if filename.startswith('Report'):
                # O resumo agora é de ativas; o extrato completo permanece inalterado.
                self.assertEqual(fingerprint(sheets['ZSD008 Completo'], historical_names=True), expected['Notas Emitidas'])
                continue
            self.assertEqual([name for name in sheets if name in expected], list(expected))
            for name, control in expected.items():
                with self.subTest(file=filename, sheet=name):
                    frame = sheets[name]
                    if name == "SAP x Prefeitura":
                        frame = frame.iloc[:control["rows"]]
                    self.assertEqual(fingerprint(frame, historical_names=filename.startswith("Report")), control)

    def test_cli_publishes_complete_run_with_manifest(self):
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            with patch("main.configure_logging"), patch("main.build_workbooks", return_value=self.workbooks):
                outputs = main.main(self.arguments("--output-dir", directory, "--layout", "tabular"))
            self.assertEqual(len(outputs), 2)
            self.assertEqual(outputs[0].parent, outputs[1].parent)
            self.assertNotEqual(outputs[0].parent, Path(directory))
            manifest = json.loads((outputs[0].parent / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["business_approval"], "pending")
            self.assertEqual(set(manifest["outputs"]), {path.name for path in outputs})
            for output in outputs:
                actual = pd.read_excel(output, sheet_name=None, dtype=object, keep_default_na=False)
                self.assertEqual(list(actual), list(self.workbooks[output.name]))
                for name, expected in self.workbooks[output.name].items():
                    if name == "Controle_Entradas":
                        continue
                    with self.subTest(file=output.name, sheet=name):
                        pd.testing.assert_frame_equal(
                            roundtrip_frame(actual[name], expected), roundtrip_frame(expected),
                            check_dtype=False, check_exact=False, atol=1e-8, rtol=1e-12,
                        )
                self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(),
                                 manifest["outputs"][output.name]["sha256"])

    def test_analysis_does_not_publish_or_create_output_directory(self):
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            destination = Path(directory) / "nao-criar"
            with patch("main.configure_logging"), patch("main.build_workbooks", return_value=self.workbooks), patch("main.publish_run") as publish, redirect_stdout(io.StringIO()) as output:
                result = main.main(self.arguments("--analisar", "--output-dir", str(destination)))
            self.assertEqual(result, [])
            publish.assert_not_called()
            self.assertFalse(destination.exists())
            self.assertIn("PREFEITURA_SEM_SAP", output.getvalue())

    def test_missing_input_is_rejected_before_processing(self):
        arguments = self.arguments()
        arguments[1] = str(ROOT / "arquivo-inexistente.csv")
        with patch("main.build_workbooks") as build, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                main.main(arguments)
        self.assertEqual(error.exception.code, 2)
        build.assert_not_called()

    def test_reader_preserves_identifier_zeroes(self):
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            path = Path(directory) / "prefeitura.csv"
            path.write_text("Numero NF;Numero RPS;Tomador;Valor Serviço;Nf Ativa\n00123;0000236763;João;1,00;Sim\n", encoding="cp1252")
            actual = read_prefeitura(path)
        self.assertEqual(actual.iloc[0]["Numero NF"], "00123")
        self.assertEqual(actual.iloc[0]["Numero RPS"], "0000236763")
        self.assertEqual(actual.iloc[0]["Tomador"], "João")

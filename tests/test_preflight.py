"""Synthetic coverage for validation-only calls and private mapping snapshots."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

import main
from src.operational import _accounts
from src.validation import SAP_COLUMNS


class PreflightTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        self.pref = root / "pref.csv"
        self.pref.write_text("Numero NF;Tomador;Valor Serviço;Nf Ativa\n1;Teste;10,00;SIM\n", encoding="utf8")
        pd.DataFrame([["1", "RV", -10]], columns=[
            "Referência", "Tipo de documento", "Montante em moeda interna"
        ]).to_excel(root / "fs.xlsx", index=False)
        z = dict.fromkeys(SAP_COLUMNS, "")
        z.update({"Nº Nota Fiscal": "1", "Valor Bruto": 12})
        pd.DataFrame([z]).to_excel(root / "z.xlsx", index=False)
        self.args = ["--prefeitura", str(self.pref), "--fs10n", str(root / "fs.xlsx"),
                     "--zsd008", str(root / "z.xlsx"), "--validar-json"]

    def test_validation_only(self):
        with patch("main.configure_logging"), patch("main.build_workbooks") as build, \
                contextlib.redirect_stdout(io.StringIO()) as stream:
            self.assertEqual(main.main(self.args), [])
            self.assertEqual({r["Fonte"] for r in json.loads(stream.getvalue())["controls"]},
                             {"Prefeitura", "FS10N", "ZSD008"})
            build.assert_not_called()

    def test_period_blocks_missing_date(self):
        with patch("main.configure_logging"), contextlib.redirect_stdout(io.StringIO()) as stream:
            with self.assertRaises(SystemExit):
                main.main(self.args + ["--competencia", "2026-06", "--criterio-data", "competencia"])
            self.assertIn("Data Base NF", json.loads(stream.getvalue())["error"])

    def test_external_mapping(self):
        path = self.root / "test.csv"
        path.write_text("Conta;Descrição Conta;Plataforma\n900;Teste;Teste\n", encoding="utf8")
        with patch.dict("os.environ", QUARTETO_MAPPING=str(path)):
            frame, metadata = _accounts(pd.DataFrame({"Descrição": ["Teste"]}))
            self.assertEqual(frame["Conta Contábil"].tolist(), ["900"])
            self.assertEqual(metadata["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(metadata["path"], "external")

"""Contrato de apresentação do modelo, com os três extratos reais congelados."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from copy import copy

from openpyxl import load_workbook

import main
from src.export import publish_run
from test_pipeline import restore_inputs
from test_september import REFERENCE

ROOT = Path(__file__).resolve().parents[1]


class ModelExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="test-quarteto-model-", dir=ROOT)
        cls.addClassCleanup(cls.directory.cleanup)
        cls.inputs = restore_inputs(REFERENCE, cls.directory.name)
        cls.books = main.build_workbooks(*cls.inputs)
        control = cls.books["Check_Faturamento.xlsx"]["Controle_Entradas"]
        cls.sources = control.attrs["layout_sources"]
        cls.outputs = publish_run(cls.books, Path(cls.directory.name) / "output", control.attrs["execution"],
                                  layout="referencia", layout_sources=cls.sources)
        cls.values = {path.name: load_workbook(path, data_only=True) for path in cls.outputs}
        cls.formulas = {path.name: load_workbook(path, data_only=False) for path in cls.outputs}
        for workbook in [*cls.values.values(), *cls.formulas.values()]:
            cls.addClassCleanup(workbook.close)

    def test_default_cli_uses_data_and_legacy_layout_is_explicit(self):
        args = [part for flag, path in zip(("prefeitura", "fs10n", "zsd008"), self.inputs)
                for part in (f"--{flag}", str(path))]
        self.assertEqual(main.get_arguments(args).layout, "dados")
        self.assertEqual(main.get_arguments([*args, "--layout", "modelo"]).layout, "dados")
        self.assertEqual(main.get_arguments([*args, "--layout", "referencia"]).layout, "referencia")
        self.assertEqual(main.get_arguments([*args, "--layout", "tabular"]).layout, "tabular")

    def test_all_expected_sections_and_formats_are_preserved(self):
        check = self.formulas["Check_Faturamento.xlsx"]
        expected = load_workbook(next((ROOT / "data/templates/referencia").glob("Check*.xlsx")), read_only=False, keep_links=False)
        try:
            self.assertEqual(check.sheetnames[:len(expected.sheetnames)], expected.sheetnames)
            self.assertEqual(copy(check["SAP x Prefeitura"]["B7"].fill), copy(expected["SAP x Prefeitura"]["B7"].fill))
            self.assertTrue(set(map(str, expected["SAP x Prefeitura"].merged_cells.ranges)) <=
                            set(map(str, check["SAP x Prefeitura"].merged_cells.ranges)))
            self.assertEqual([sheet.title for sheet in check if sheet.sheet_state == "visible"],
                             [sheet.title for sheet in expected if sheet.sheet_state == "visible"])
            for sheet in expected:
                self.assertEqual(check[sheet.title].sheet_state, sheet.sheet_state)
        finally:
            expected.close()
        report = self.formulas["Report_Faturamento.xlsx"]
        for name in ["Análise", "SAP x Prefeitura", "BALANCETE", "ReceitaDetalhadaStelo_2024", "AntiFraude"]:
            self.assertIn(name, report.sheetnames)
        self.assertTrue(any(name.startswith("Notas Emitidas ") for name in report.sheetnames))
        self.assertNotIn("Notas Emitidas Outubro 2026", report.sheetnames)
        reference = load_workbook(next((ROOT / "data/templates/referencia").glob("Report*.xlsx")), keep_links=False)
        try:
            for address in ("E1", "E2", "H1", "I1", "J1"):
                self.assertEqual(copy(report["Análise"][address].font), copy(reference["Análise"][address].font))
            self.assertEqual(report["Análise"].row_dimensions[1].height, reference["Análise"].row_dimensions[1].height)
        finally:
            reference.close()

    def test_technical_diagnostics_do_not_become_presentation_tabs(self):
        for workbook in self.formulas.values():
            for name in ("Controle_Execucao", "Controle_Entradas", "Resumo_Conciliação", "Divergencias_Valor"):
                self.assertEqual(workbook[name].sheet_state, "hidden")
            summary = workbook["SAP x Prefeitura"]
            self.assertEqual(summary["C3"].value, "Saldo Prefeitura ativa")
            self.assertEqual(summary["C19"].value, "Diferença (Prefeitura ativa x SAP)")
            self.assertIsNone(summary["B22"].value)
            self.assertIsNone(summary["B24"].value)
            self.assertIn("$B$1:$F$23", str(summary.print_area))
            self.assertEqual(summary.page_setup.fitToWidth, 1)
            self.assertEqual(summary.page_setup.fitToHeight, 1)
        report = self.formulas["Report_Faturamento.xlsx"]
        self.assertEqual([sheet.title for sheet in report if sheet.sheet_state == "visible"], [
            "Análise", "SAP x Prefeitura", "Notas Emitidas Atual", "Setup Atual", "Contratos Cielo Atual",
        ])

    def test_current_rows_replace_old_template_records(self):
        for name, workbook in self.values.items():
            summary = workbook['SAP x Prefeitura']
            expected = self.books[name]['SAP x Prefeitura'].set_index('Indicador')['Valor']
            self.assertAlmostEqual(summary['D17'].value, -expected['Saldo SAP'], places=6)
            self.assertAlmostEqual(summary['D3'].value + summary['D17'].value, summary['D19'].value, places=6)
        check = self.values["Check_Faturamento.xlsx"]
        active = self.books["Check_Faturamento.xlsx"]["Prefeitura Emitidas"]
        self.assertEqual(check["Prefeitura - Notas emitidas"].max_row - 2, len(active))
        self.assertAlmostEqual(check["SAP x Prefeitura"]["D3"].value, active["Valor Serviço"].sum(), places=6)
        report = self.values["Report_Faturamento.xlsx"]
        zsd008 = self.books["Report_Faturamento.xlsx"]["Notas Emitidas"]
        detail = report[next(name for name in report.sheetnames if name.startswith("Notas Emitidas "))]
        self.assertEqual(detail.max_row - 2, len(zsd008))
        self.assertAlmostEqual(detail["C1"].value, zsd008["Valor Bruto"].sum(), places=6)
        self.assertEqual(check["Excecoes"].max_row - 1, 113)
        self.assertEqual(report["Nao_Conciliadas"].max_row - 1, len(self.books["Report_Faturamento.xlsx"]["Nao_Conciliadas"]))

    def test_missing_history_does_not_reuse_reference_values(self):
        for filename in self.values:
            summary = self.values[filename]["SAP x Prefeitura"]
            for row in [3, *range(7, 20)]:
                if row not in (18,):
                    self.assertEqual(summary.cell(row, 5).value, "n.a.")
        report = self.values["Report_Faturamento.xlsx"]
        self.assertEqual(report["Análise"]["H8"].value, "n.a.")
        self.assertEqual(report["Análise"]["I8"].value, "n.a.")
        self.assertEqual(report["AntiFraude"]["B2"].value, "n.a.")
        self.assertEqual(report["ReceitaDetalhadaStelo_2024"]["D2"].value, "n.a.")
        self.assertIn("Pendente", self.values["Check_Faturamento.xlsx"]["Reclassificações - Ok"]["A4"].value)

    def test_analysis_accounts_for_unmapped_products_without_losing_total(self):
        report = self.values["Report_Faturamento.xlsx"]
        total = self.books["Report_Faturamento.xlsx"]["Notas Emitidas"]["Valor Bruto"].sum()
        analysis = report["Análise"]
        self.assertAlmostEqual(analysis["E67"].value, total, places=6)
        self.assertAlmostEqual(analysis["E2"].value + analysis["E68"].value, total, places=6)
        for row in (14, 21, 32, 58, 64):
            self.assertAlmostEqual(analysis[f"E{row}"].value, analysis[f"F{row}"].value, places=6)
        self.assertAlmostEqual(analysis["F28"].value, analysis["E28"].value, places=6)
        names = [analysis.cell(row, 4).value for row in range(8, 64)
                 if str(analysis.cell(row, 2).value or "").isdigit()]
        zsd008 = self.books["Report_Faturamento.xlsx"]["Notas Emitidas"]
        mask = zsd008["Descrição"].str.strip().str.casefold().isin({str(name).strip().casefold() for name in names})
        self.assertAlmostEqual(analysis["E2"].value, zsd008.loc[mask, "Valor Bruto"].sum(), places=6)

    def test_no_external_formulas_or_formula_errors_survive(self):
        for workbook in self.formulas.values():
            self.assertFalse(workbook._external_links)
            self.assertFalse(workbook.defined_names)
            self.assertEqual(workbook.active, workbook.worksheets[0])
            for sheet in workbook:
                for row in sheet:
                    for cell in row:
                        self.assertNotEqual(cell.data_type, "e", f"{sheet.title}/{cell.coordinate}")
                        if cell.data_type == "f":
                            self.assertNotIn("[", cell.value)
                            self.assertNotIn("#REF!", cell.value)
            self.assertEqual(workbook.calculation.calcMode, "auto")
        for workbook in self.values.values():
            for sheet in workbook:
                self.assertFalse(any(cell.data_type == "e" for row in sheet for cell in row))

    def test_manifest_covers_templates_outputs_and_pending_sections(self):
        audit = json.loads((self.outputs[0].parent / "manifest.json").read_text(encoding="utf8"))
        self.assertEqual(audit["business_approval"], "pending")
        for path in self.outputs:
            record = audit["outputs"][path.name]
            self.assertEqual(record["layout"], "modelo")
            self.assertTrue(record["pending_blocks"])
            self.assertEqual(record["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            template = ROOT / "data/templates/referencia" / record["template"]
            self.assertEqual(record["template_sha256"], hashlib.sha256(template.read_bytes()).hexdigest())
            self.assertEqual(set(record["sheets"]), set(self.formulas[path.name].sheetnames))
            self.assertEqual(record["presentation_contract"], "financial_reference_v1")
            self.assertEqual(record["visible_sheets"], [sheet.title for sheet in self.formulas[path.name]
                                                       if sheet.sheet_state == "visible"])


if __name__ == "__main__":
    unittest.main()

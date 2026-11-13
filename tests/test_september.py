"""Segundo cenário real, com controles independentes já analisados em outubro."""

import tempfile
import unittest
from pathlib import Path

import main
from test_pipeline import restore_inputs

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = {
    "baseline_commit": "4ef0e39",
    "inputs": {
        "data/raw/prefeitura/469741ED45SET2026.csv": "d3d156bbd4a48f8087c7d9ed5d274438b25e9c31c2b44401fb6262c1bd78d5ee",
        "data/raw/fs10n/fs10n - setembro.XLSX": "9e9c94345bae84d625729b36aaa1b8459996ffcd00565e521486c4057be01be8",
        "data/raw/zsd008/zsd008 - setembro.XLSX": "850ce746951c826a39bd61c788e1b5659cb79b49766aa49258bec7efe148485f",
    },
}


class SeptemberTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="test-quarteto-september-", dir=ROOT)
        cls.addClassCleanup(cls.directory.cleanup)
        cls.inputs = restore_inputs(REFERENCE, cls.directory.name)
        cls.workbooks = main.build_workbooks(*cls.inputs)

    def test_254_absences_are_not_the_net_difference_of_30(self):
        report = self.workbooks["Report_Faturamento.xlsx"]
        summary = report["SAP x Prefeitura"].set_index("Indicador")["Valor"]
        self.assertEqual(summary["Qtd NFs Prefeitura"], 2239)
        self.assertEqual(summary["Qtd NFs Billing"], 2209)
        self.assertEqual(summary["Qtd NFs Comuns"], 2097)
        self.assertEqual(summary["Qtd Somente Prefeitura"], 142)
        self.assertEqual(summary["Qtd Somente Billing"], 112)
        self.assertEqual(summary["Qtd Não Conciliadas"], 254)
        self.assertEqual(len(report["Nao_Conciliadas"]), 254)
        self.assertAlmostEqual(summary["Diferença"], 812818.54, places=6)
        self.assertAlmostEqual(report["Nao_Conciliadas"]["Diferença"].sum(), 812818.54, places=6)

    def test_check_has_113_exceptions_and_preserves_known_totals(self):
        check = self.workbooks["Check_Faturamento.xlsx"]
        summary = check["SAP x Prefeitura"].set_index("Indicador")["Valor"]
        self.assertEqual(summary["Qtd Exceções"], 113)
        self.assertEqual(len(check["Excecoes"]), 113)
        self.assertEqual(len(check["Notas Emitidas Razao"]), 2430)
        self.assertAlmostEqual(summary["Diferença"], 4472099.73, places=6)

    def test_operational_sections_preserve_september_controls_and_all_source_rows(self):
        from src.operational import prepare_operational
        sources = self.workbooks['Check_Faturamento.xlsx']['Controle_Entradas'].attrs['layout_sources']
        result, _ = prepare_operational(self.workbooks, sources)
        check, report = result['Check_Faturamento.xlsx'], result['Report_Faturamento.xlsx']
        self.assertEqual(len(report['Nao_Conciliadas']), 254)
        self.assertEqual(len(check['Excecoes']), 113)
        self.assertEqual(len(report['Notas Emitidas']), 2561)
        self.assertEqual(len(check['Prefeitura - Notas emitidas']) + len(check['Prefeitura completo canceladas']), 2239)
        self.assertEqual(len(check['Notas emitidas - Razão']), sources['FS10N']['Tipo de documento'].str.strip().str.upper().eq('RV').sum())
        self.assertAlmostEqual(report['Análise']['Valor'].sum(), sources['ZSD008']['Valor Bruto'].sum(), places=6)
        self.assertAlmostEqual(report['Receita por Mês']['Valor'].sum(), sources['ZSD008']['Valor Bruto'].sum(), places=6)

    def test_common_values_are_compatible_and_quality_is_visible(self):
        for sheets in self.workbooks.values():
            self.assertTrue(sheets["Divergencias_Valor"].empty)
            self.assertTrue(sheets["Controle_Entradas"]["Resultado"].eq("AVISO").any())
        self.assertTrue(self.workbooks["Report_Faturamento.xlsx"]["Canceladas_Billing"].empty)

    def test_emission_cutoff_rejects_mixed_month_inputs(self):
        with self.assertRaisesRegex(ValueError, "ZSD008/Data Emi NF"):
            main.build_workbooks(*self.inputs, competence="2026-09", date_basis="emissao")

    def test_competence_cutoff_rejects_august_records(self):
        with self.assertRaisesRegex(ValueError, "Prefeitura/Data Base NF"):
            main.build_workbooks(*self.inputs, competence="2026-09", date_basis="competencia")


if __name__ == "__main__":
    unittest.main()

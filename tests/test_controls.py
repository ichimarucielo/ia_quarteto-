import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from src.check import build_check
from src.export import export_workbook, publish_run
from src.ingestion import read_fs10n, read_prefeitura, read_zsd008
from src.reconciliation import compare_values
from src.report import build_report
from src.validation import control_inputs, validate_companies
from test_rules import zsd008, prefeitura

ROOT = Path(__file__).resolve().parents[1]


class BusinessControlsTests(unittest.TestCase):
    def test_check_normalizes_status_document_type_and_integer_suffix(self):
        left = prefeitura([["123", "A", 10, " Sim "]])
        right = pd.DataFrame([["123.0", " rv ", -10]], columns=["Referência", "Tipo de documento", "Montante em moeda interna"])
        result = build_check(left, right)
        self.assertEqual(len(result["Prefeitura Emitidas"]), 1)
        self.assertTrue(result["Excecoes"].empty)

    def test_check_distinguishes_unique_nfs_from_exception_rows(self):
        left = prefeitura([["10", "A", 5, "SIM"], ["10", "A", 5, "SIM"]])
        right = pd.DataFrame(columns=["Referência", "Tipo de documento", "Montante em moeda interna"])
        result = build_check(left, right)
        summary = result["SAP x Prefeitura"].set_index("Indicador")["Valor"]
        self.assertEqual(summary["Qtd Exceções"], 1)
        self.assertEqual(summary["Qtd Linhas Exceções"], 2)
        self.assertEqual(summary["Valor Exceções"], 10)

    def test_opposite_value_errors_do_not_disappear_in_zero_total(self):
        left = prefeitura([["10", "A", 100, "SIM"], ["20", "B", 100, "SIM"]])
        right = zsd008([["10", "A", 90], ["20", "B", 110]])
        result = build_report(left, right)
        self.assertEqual(result["SAP x Prefeitura"].iloc[2]["Valor"], 0)
        self.assertEqual(result["Divergencias_Valor"]["Diferença"].tolist(), [10, -10])
        self.assertTrue(result["Nao_Conciliadas"].empty)

    def test_value_comparison_aggregates_and_uses_cent_tolerance(self):
        left = prefeitura([["10", "A", 100, "SIM"], ["20", "B", 100, "SIM"]])
        right = zsd008([["10", "A", 40], ["10", "A", 59.99], ["20", "B", 99.98]])
        actual = compare_values(left, right, other_key="Nº Nota Fiscal", other_value="Valor Bruto")
        self.assertEqual(actual["NF"].tolist(), ["20"])
        self.assertEqual(actual["Diferença"].tolist(), [0.02])

    def test_cancellation_is_visible_without_creating_fake_absence(self):
        result = build_report(prefeitura([["10", "A", 10, "Cancelada"]]), zsd008([["10", "A", 10]]))
        self.assertTrue(result["Nao_Conciliadas"].empty)
        self.assertEqual(len(result["Canceladas_SAP"]), 1)

    def test_same_nf_different_customer_is_visible(self):
        left, right = prefeitura([["10", "A", 10, "SIM"]]), zsd008([["10", "B", 10]])
        left["CNPJ"], right["CNPJ"] = "123", "456"
        self.assertEqual(len(build_report(left, right)["Cadastro_Divergente"]), 1)

    def test_duplicate_nf_with_conflicting_customer_or_status_is_blocked(self):
        left = prefeitura([["10", "A", 5, "SIM"], ["10", "A", 5, "CANCELADA"]])
        with self.assertRaisesRegex(ValueError, "conflitante"):
            build_report(left, zsd008([["10", "A", 10]]))
        left["Nf Ativa"] = "SIM"
        left["CNPJ"] = ["123", "456"]
        with self.assertRaisesRegex(ValueError, "conflitante"):
            build_report(left, zsd008([["10", "A", 10]]))

    def test_unknown_status_is_not_silently_dropped(self):
        left = prefeitura([["10", "A", 10, "DESCONHECIDA"]])
        with self.assertRaisesRegex(ValueError, "situação"):
            build_report(left, zsd008([["10", "A", 10]]))

    def test_negative_cancellation_description_is_not_interpreted_as_cancelled(self):
        left = prefeitura([["10", "A", 10, "NÃO CANCELADA"]])
        with self.assertRaisesRegex(ValueError, "situação"):
            build_report(left, zsd008([["10", "A", 10]]))

    def test_invalid_key_blocks_summary_detail_mismatch(self):
        left = prefeitura([["", "A", 100, "SIM"]])
        with self.assertRaisesRegex(ValueError, "NFs inválidas"):
            build_report(left, zsd008([]))

    def test_summary_counts_both_sides_not_net_difference(self):
        left = prefeitura([["10", "A", 10, "SIM"], ["20", "B", 10, "SIM"]])
        result = build_report(left, zsd008([["10", "A", 10], ["30", "C", 10]]))
        summary = result["SAP x Prefeitura"].set_index("Indicador")["Valor"]
        self.assertEqual(summary["Qtd NFs Prefeitura"] - summary["Qtd NFs SAP"], 1)
        self.assertEqual(summary["Qtd Não Conciliadas"], 1)
        self.assertEqual(summary["Qtd Somente Prefeitura"], 1)
        self.assertEqual(summary["Qtd Somente SAP"], 0)
        self.assertEqual(len(result['SAP_Sem_Prefeitura']), 1)


class ScopeTests(unittest.TestCase):
    def sources(self):
        return {
            "Prefeitura": pd.DataFrame({"Numero NF": ["1"], "Data NF": ["01/10/2026"], "Data Base NF": ["30/09/2026"]}),
            "ZSD008": pd.DataFrame({"Nº Nota Fiscal": ["1"], "Data Emi NF": [pd.Timestamp("2026-10-01")], "Data RPS": [pd.Timestamp("2026-09-30")]}),
            "FS10N": pd.DataFrame({"Referência": ["1"], "Data do documento": [pd.Timestamp("2026-09-30")], "Data de lançamento": [pd.Timestamp("2026-09-30")]}),
        }

    def test_competence_and_emission_have_distinct_meaning(self):
        control = control_inputs(self.sources(), competence="2026-09", date_basis="competencia")
        self.assertFalse(control.empty)
        with self.assertRaisesRegex(ValueError, "fora de 2026-09"):
            control_inputs(self.sources(), competence="2026-09", date_basis="emissao")

    def test_no_period_keeps_all_rows_and_reports_warning(self):
        sources = self.sources()
        control = control_inputs(sources)
        self.assertTrue(control["Verificação"].eq("Período").any())
        self.assertEqual(len(sources["Prefeitura"]), 1)

    def test_invalid_date_and_missing_date_column_block_selected_period(self):
        sources = self.sources()
        sources["Prefeitura"]["Data Base NF"] = "invalido"
        with self.assertRaisesRegex(ValueError, "data inválida"):
            control_inputs(sources, competence="2026-09", date_basis="competencia")
        del sources["Prefeitura"]["Data Base NF"]
        with self.assertRaisesRegex(ValueError, "coluna"):
            control_inputs(sources, competence="2026-09", date_basis="competencia")

    def test_ambiguous_or_invalid_period_request_is_blocked(self):
        for month, basis in [("2026-13", "emissao"), ("2026-09", None), (None, "competencia")]:
            with self.subTest(month=month, basis=basis), self.assertRaises(ValueError):
                control_inputs(self.sources(), competence=month, date_basis=basis)

    def test_multiple_or_different_companies_are_blocked(self):
        with self.assertRaisesRegex(ValueError, "múltiplas"):
            validate_companies({"FS10N": pd.DataFrame({"Empresa": ["A", "B"]})})
        with self.assertRaisesRegex(ValueError, "incompatíveis"):
            validate_companies({"FS10N": pd.DataFrame({"Empresa": ["A"]}), "ZSD008": pd.DataFrame({"Empresa": ["B"]})})


class ReadingAndPublicationTests(unittest.TestCase):
    def test_text_is_not_exported_as_executable_formula_and_zeroes_remain_text(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            path = export_workbook({"Dados": pd.DataFrame({"NF": ["0001"], "Texto": ["=1+1"]})}, Path(directory) / "test.xlsx")
            workbook = load_workbook(path, data_only=False)
            try:
                self.assertEqual(workbook["Dados"]["A2"].value, "0001")
                self.assertEqual(workbook["Dados"]["B2"].value, "=1+1")
                self.assertEqual(workbook["Dados"]["B2"].data_type, "s")
            finally:
                workbook.close()
    def test_layout_errors_are_identified_by_source(self):
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            path = Path(directory) / "wrong.csv"
            path.write_text("Numero NF;Tomador\n001;Cliente\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Prefeitura: colunas"):
                read_prefeitura(path)
            with patch("src.ingestion.pd.read_excel", return_value=pd.DataFrame({"NF": [1]})):
                with self.assertRaisesRegex(ValueError, "ZSD008: colunas"):
                    read_zsd008(Path("wrong.xlsx"))

    def test_duplicate_critical_csv_header_is_not_accepted_after_pandas_renaming(self):
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            path = Path(directory) / "duplicated.csv"
            path.write_text("Numero NF;Tomador;Valor Serviço;Valor Serviço;Nf Ativa\n1;A;1,00;9,00;Sim\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "repetidas"):
                read_prefeitura(path)

    def test_fs10n_detects_shifted_header_and_keeps_rows(self):
        raw = pd.DataFrame([
            ["Relatório SAP", None, None], [None, None, None],
            [" Referência ", "Tipo de documento", "Montante em moeda interna"], ["001", "RV", -10],
        ])
        with patch("src.ingestion.pd.read_excel", return_value=raw):
            result = read_fs10n(Path("fs10n.xlsx"))
        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["Referência"], "001")

    def test_second_export_failure_publishes_nothing_and_preserves_history(self):
        books = {"Check.xlsx": {"Dados": pd.DataFrame({"Valor": [1]})}, "Report.xlsx": {"Dados": pd.DataFrame({"Valor": [2]})}}
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            root = Path(directory)
            original = root / "historico.txt"
            original.write_text("preservar", encoding="utf-8")
            count = 0
            def fail_second(sheets, path):
                nonlocal count
                count += 1
                if count == 2:
                    raise PermissionError("simulated export failure")
                return export_workbook(sheets, path)
            with patch("src.export.export_workbook", side_effect=fail_second):
                with self.assertRaises(PermissionError):
                    publish_run(books, root)
            self.assertEqual(list(root.iterdir()), [original])
            self.assertEqual(original.read_text(encoding="utf-8"), "preservar")

    def test_repeated_executions_have_independent_directories(self):
        books = {"Report.xlsx": {"Dados": pd.DataFrame({"Valor": [1]})}}
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            first = publish_run(books, Path(directory))
            second = publish_run(books, Path(directory))
            self.assertNotEqual(first[0].parent, second[0].parent)
            self.assertTrue(first[0].is_file())
            self.assertTrue(second[0].is_file())

    def test_transient_windows_publication_lock_is_retried(self):
        books = {"Report.xlsx": {"Dados": pd.DataFrame({"Valor": [1]})}}
        original_rename = Path.rename
        attempts = 0
        def transient_lock(source, target):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise PermissionError("temporary Windows lock")
            return original_rename(source, target)
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            with patch("src.export.Path.rename", autospec=True, side_effect=transient_lock), patch("src.export.time.sleep"):
                outputs = publish_run(books, Path(directory))
            self.assertEqual(attempts, 3)
            self.assertTrue(outputs[0].is_file())

    def test_persistent_publication_failure_never_publishes_partial_run(self):
        books = {"Report.xlsx": {"Dados": pd.DataFrame({"Valor": [1]})}}
        with tempfile.TemporaryDirectory(prefix="test-quarteto-", dir=ROOT) as directory:
            with patch("src.export.Path.rename", side_effect=PermissionError("permanent lock")), patch("src.export.time.sleep"):
                with self.assertRaises(PermissionError):
                    publish_run(books, Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()

import unittest

import pandas as pd

from src.check import build_check
from src.normalization import normalize_fs10n, normalize_prefeitura, normalize_nf
from src.reconciliation import find_unmatched
from src.report import SAP_COLUMNS, build_report


def prefeitura(rows):
    return pd.DataFrame(rows, columns=["Numero NF", "Tomador", "Valor Serviço", "Nf Ativa"])


def zsd008(rows):
    dataframe = pd.DataFrame(rows, columns=["Nº Nota Fiscal", "Razão Social", "Valor Bruto"])
    for column in SAP_COLUMNS:
        if column not in dataframe:
            dataframe[column] = ""
    return dataframe[SAP_COLUMNS]


class ReconciliationTests(unittest.TestCase):
    def test_groups_each_source_before_comparison(self):
        left = prefeitura([
            ["10", "A", 30, "SIM"], ["10", "A", 20, "SIM"],
            ["20", "B", 7, "SIM"], ["20", "B", 8, "SIM"],
        ])
        right = zsd008([
            ["10.0", "A", 15], ["10.0", "A", 35],
            ["30", "C", 4], ["30", "C", 6],
        ])
        actual = find_unmatched(left, right)
        self.assertEqual(actual["Tipo Exceção"].tolist(), [
            "PREFEITURA_SEM_SAP", "SAP_SEM_PREFEITURA",
        ])
        self.assertEqual(actual["Diferença"].tolist(), [15, -10])
        self.assertEqual(actual["Diferença"].sum(), 5)
        self.assertNotIn("_nf", left.columns)
        self.assertNotIn("_nf", right.columns)

    def test_common_nf_with_different_value_or_cancelled_status_is_not_unmatched(self):
        left = prefeitura([["001", "A", 100, "CANCELADA"]])
        right = zsd008([["001.0", "A", 90]])
        report = build_report(left, right)
        self.assertTrue(report["Nao_Conciliadas"].empty)
        self.assertEqual(report["SAP x Prefeitura"].iloc[2]["Valor"], 0)
        self.assertTrue(report["Notas Emitidas"].empty)
        self.assertEqual(len(report["ZSD008 Canceladas"]), 1)

    def test_invalid_keys_do_not_become_exceptions(self):
        left = prefeitura([[key, "A", 10, "SIM"] for key in (None, "", "nan", "none", "0")])
        right = zsd008([[key, "B", 20] for key in (None, "", "nan", "none", "0")])
        with self.assertRaisesRegex(ValueError, "NFs inválidas"):
            find_unmatched(left, right)

    def test_one_sided_and_empty_sources_have_stable_columns(self):
        empty_left, empty_right = prefeitura([]), zsd008([])
        self.assertEqual(len(find_unmatched(empty_left, empty_right).columns), 11)
        actual = find_unmatched(empty_left, zsd008([["9", "A", 20]]))
        self.assertEqual(actual["Diferença"].tolist(), [-20])


class CheckTests(unittest.TestCase):
    def test_cancelled_and_unconfirmed_sap_records_are_separate_from_active_comparisons(self):
        left = prefeitura([['10', 'A', 10, 'SIM'], ['20', 'B', 20, 'SIM'], ['30', 'C', 99, 'CANCELADA']])
        right = zsd008([['10', 'A', 10], ['30', 'C', 999], ['40', 'D', 7]])
        report = build_report(left, right)
        summary = report['SAP x Prefeitura'].set_index('Indicador')['Valor']
        self.assertEqual(summary['Saldo Prefeitura'], 30)
        self.assertEqual(summary['Saldo SAP'], 10)
        self.assertEqual(summary['Diferença'], 20)
        self.assertEqual(report['Nao_Conciliadas']['NF Prefeitura'].tolist(), ['20'])
        self.assertEqual(report['ZSD008 Canceladas']['Nº Nota Fiscal'].tolist(), ['30'])
        self.assertEqual(report['SAP_Sem_Prefeitura']['Nº Nota Fiscal'].tolist(), ['40'])
        self.assertEqual(len(report['ZSD008 Completo']), 3)
        fs = pd.DataFrame([['10', 'RV', -10], ['30', 'RV', -999], ['40', 'RV', -7]],
                          columns=['Referência', 'Tipo de documento', 'Montante em moeda interna'])
        check = build_check(left, fs)
        self.assertEqual(check['RV_Canceladas']['Referência'].tolist(), ['30'])
        self.assertEqual(check['RV_Sem_Prefeitura_Ativa']['Referência'].tolist(), ['40'])
        self.assertEqual(check['SAP x Prefeitura'].iloc[2]['Valor'], 20)

    def test_rv_exact_match_active_only_and_no_deduplication(self):
        left = prefeitura([["10", "A", 20, "SIM"], ["20", "B", 10, "CANCELADA"]])
        right = pd.DataFrame([
            ["10", "RV", -10], ["10", "RV", -10],
            ["20", "RV", -10], ["RPS / 10", "RV", -99],
            ["10", "EF", 20], ["10", "DG", 5],
        ], columns=["Referência", "Tipo de documento", "Montante em moeda interna"])
        actual = build_check(left, right)
        self.assertEqual(len(actual["Notas Emitidas Razao"]), 2)
        self.assertEqual(len(actual["Prefeitura Canceladas"]), 1)
        self.assertEqual(len(actual["Cancelamentos"]), 2)
        self.assertTrue(actual["Excecoes"].empty)
        self.assertEqual(actual["SAP x Prefeitura"].iloc[1]["Valor"], 20)

    def test_sap_balance_is_absolute_of_sum(self):
        left = prefeitura([["10", "A", 8, "SIM"]])
        right = pd.DataFrame([
            ["10", "RV", -10], ["10", "RV", 2],
        ], columns=["Referência", "Tipo de documento", "Montante em moeda interna"])
        actual = build_check(left, right)
        self.assertEqual(actual["SAP x Prefeitura"].iloc[1]["Valor"], 8)


class NormalizationTests(unittest.TestCase):
    def test_money_identifiers_and_original_data_are_preserved(self):
        original = pd.DataFrame({
            " Numero NF ": ["00123.0"], "Numerp RPS": ["0000236763"],
            "CNPJ": ["123"], "Valor Serviço": ["1.234,56"],
            "Total NF": ["1.234,56"], "Valor Fatura": ["invalido"],
        })
        actual = normalize_prefeitura(original)
        self.assertEqual(actual.iloc[0]["Numero NF"], "00123")
        self.assertEqual(actual.iloc[0]["Numerp RPS"], "0000236763")
        self.assertEqual(actual.iloc[0]["CNPJ"], "00000000000123")
        self.assertEqual(actual.iloc[0]["Valor Serviço"], 1234.56)
        self.assertTrue(pd.isna(actual.iloc[0]["Valor Fatura"]))
        self.assertEqual(len(actual.attrs["quality_issues"]), 1)
        self.assertIn(" Numero NF ", original.columns)

    def test_fs10n_retains_rows_and_drops_empty_header(self):
        original = pd.DataFrame({" Montante em moeda interna ": ["10", "-2,50"], float("nan"): [1, 2]})
        actual = normalize_fs10n(original)
        self.assertEqual(actual.columns.tolist(), ["Montante em moeda interna"])
        self.assertEqual(actual["Montante em moeda interna"].tolist(), [10, -2.5])

    def test_locale_and_numeric_money_are_not_multiplied(self):
        original = pd.DataFrame({"Valor Serviço": ["1234.56", "1.234,56", 1234.56, "1,234.56", "R$ 1.234,56", "(1.234,56)"]})
        normalized = normalize_prefeitura(original)
        self.assertEqual(normalized["Valor Serviço"].tolist(), [1234.56] * 5 + [-1234.56])
        pd.testing.assert_frame_equal(normalize_prefeitura(normalized), normalized)

    def test_required_money_rejects_invalid_missing_and_ambiguous_values(self):
        for value in ("invalido", None, float("inf"), "1.234", True):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "Valor Serviço"):
                normalize_prefeitura(pd.DataFrame({"Valor Serviço": [value]}))
        with self.assertRaisesRegex(ValueError, "FS10N"):
            normalize_fs10n(pd.DataFrame({"Montante em moeda interna": ["invalido"]}))

    def test_identifier_cleanup_removes_only_integer_suffix(self):
        actual = normalize_nf(pd.Series(["00123.0", "123.01", "123.000", None, "0001"]))
        self.assertEqual(actual.tolist(), ["00123", "123.01", "123", "", "0001"])


if __name__ == "__main__":
    unittest.main()

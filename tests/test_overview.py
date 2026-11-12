"""Painel integrado: granularidade NF, ausência real e vínculo aos diagnósticos."""
from pathlib import Path
import tempfile
import unittest

import pandas as pd
from openpyxl import load_workbook

from src.check import build_check
from src.overview import OUTPUT, build_overview
from src.overview_export import export_overview


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.pref = pd.DataFrame({"Numero NF": ["001", "002"], "Tomador": ["A", "B"],
                                  "Nf Ativa": ["SIM", "CANCELADA"], "Valor Serviço": [100., 50.]})
        self.billing = pd.DataFrame({"Nº Nota Fiscal": ["001", "003"], "Valor Bruto": [110., 25.],
                                     "Razão Social": ["A", "C"], "Descrição": ["X", "Y"]})
        self.sap = pd.DataFrame({"Referência": ["001", "004", "001/002", "002"],
                                "Tipo de documento": ["RV", "RV", "RV", "DG"],
                                "Montante em moeda interna": [-95., -40., -5., 50.]})
        self.sources = {"Prefeitura": self.pref, "FS10N": self.sap, "ZSD008": self.billing}
        check = build_check(self.pref, self.sap)
        check["Controle_Entradas"] = pd.DataFrame({"Fonte": ["Teste"], "Resultado": ["OK"]})
        # Diagnósticos com a mesma NF em duas categorias e duas ausências distintas.
        report = {"Nao_Conciliadas": pd.DataFrame({"NF Prefeitura": ["002", ""], "NF Billing": ["", "003"]}),
                  "Divergencias_Valor": pd.DataFrame({"NF": ["001"]}),
                  "Canceladas_Billing": pd.DataFrame(columns=["Numero NF"]),
                  "Cadastro_Divergente": pd.DataFrame(columns=["NF"])}
        self.books = {"Check_Faturamento.xlsx": check, "Report_Faturamento.xlsx": report}
        self.overview = build_overview(self.sources, self.books)

    def test_overlapping_alerts_count_unique_nfs(self):
        metrics = self.overview["Métricas"].set_index("Indicador")["Valor"]
        self.assertEqual(metrics["NFs únicas com alerta"], 4)
        self.assertEqual(self.overview["Diagnósticos"]["NFs únicas na categoria"].sum(), 5)
        self.assertEqual(metrics["Billing — valor bruto"], 135)
        self.assertEqual(metrics["SAP — RV do Check (absoluto da soma)"], 95)

    def test_missing_source_is_not_zero_and_compound_reference_is_separate(self):
        detail = self.overview["Conciliação por NF"].set_index("NF")
        self.assertTrue(pd.isna(detail.loc["003", "Valor Prefeitura"]))
        self.assertTrue(pd.isna(detail.loc["003", "Dif. Prefeitura - Billing"]))
        self.assertEqual(detail.loc["001", "Dif. Prefeitura - Billing"], -10)
        self.assertNotIn("001/002", detail.index)
        self.assertEqual(self.overview["RV sem referência"]["Referência"].tolist(), ["001/002"])
        self.assertAlmostEqual(self.overview["Movimento por conta"]["Movimento"].sum(), -90)

    def test_export_has_dashboard_chart_and_current_cached_kpis(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / OUTPUT
            export_overview(self.overview, path, {})
            book = load_workbook(path, data_only=True)
            self.assertEqual(book["Painel Geral"]["A7"].value, 135)
            self.assertEqual(book["Painel Geral"]["M7"].value, 4)
            self.assertIn("não validado", book["Painel Geral"]["A4"].value)
            self.assertEqual(book["Painel Geral"]["A28"].value, "001")
            self.assertEqual(book["Conciliação por NF"]["A2"].value, "001")
            self.assertEqual(len(book["Painel Geral"]._charts), 1)
            series = book["Painel Geral"]._charts[0].series[0]
            self.assertEqual(series.cat.strRef.strCache.pt[0].v, "Ausências")
            self.assertEqual(series.val.numRef.numCache.pt[0].v, 2)
            book.close()

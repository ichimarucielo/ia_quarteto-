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
        self.zsd008 = pd.DataFrame({"Nº Nota Fiscal": ["001", "003"], "Valor Bruto": [110., 25.],
                                     "Razão Social": ["A", "C"], "Descrição": ["X", "Y"]})
        self.sap = pd.DataFrame({"Referência": ["001", "004", "001/002", "002"],
                                "Tipo de documento": ["RV", "RV", "RV", "DG"],
                                "Montante em moeda interna": [-95., -40., -5., 50.]})
        self.sources = {"Prefeitura": self.pref, "FS10N": self.sap, "ZSD008": self.zsd008}
        check = build_check(self.pref, self.sap)
        check["Controle_Entradas"] = pd.DataFrame({"Fonte": ["Teste"], "Resultado": ["OK"]})
        # Diagnósticos com a mesma NF em duas categorias e duas ausências distintas.
        report = {"Nao_Conciliadas": pd.DataFrame({"NF Prefeitura": ["002", ""], "NF SAP": ["", "003"]}),
                  "Divergencias_Valor": pd.DataFrame({"NF": ["001"]}),
                  "Canceladas_SAP": pd.DataFrame(columns=["Numero NF"]),
                  "Cadastro_Divergente": pd.DataFrame(columns=["NF"])}
        self.books = {"Check_Faturamento.xlsx": check, "Report_Faturamento.xlsx": report}
        self.overview = build_overview(self.sources, self.books)

    def test_overlapping_alerts_count_unique_nfs(self):
        metrics = self.overview["Métricas"].set_index("Indicador")["Valor"]
        self.assertEqual(metrics["NFs únicas com alerta"], 1)
        self.assertEqual(self.overview["Diagnósticos"]["NFs únicas na categoria"].sum(), 2)
        self.assertEqual(metrics["SAP — valor bruto"], 110)
        self.assertEqual(metrics["SAP — RV do Check (absoluto da soma)"], 95)

    def test_missing_source_is_not_zero_and_compound_reference_is_separate(self):
        detail = self.overview["Conciliação por NF"].set_index("NF")
        self.assertEqual(detail.index.tolist(), ['001'])
        self.assertEqual(self.overview['Prefeitura Canceladas']['Numero NF'].tolist(), ['002'])
        self.assertEqual(self.overview['ZSD008 Sem Prefeitura']['Nº Nota Fiscal'].tolist(), ['003'])
        self.assertEqual(detail.loc["001", "Dif. Prefeitura - SAP"], -10)
        self.assertNotIn("001/002", detail.index)
        self.assertEqual(self.overview["RV sem referência"]["Referência"].tolist(), ["001/002"])
        self.assertAlmostEqual(self.overview["Movimento por conta"]["Movimento"].sum(), -90)

    def test_export_has_dashboard_chart_and_current_cached_kpis(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / OUTPUT
            export_overview(self.overview, path, {})
            book = load_workbook(path, data_only=True)
            self.assertEqual(book["Painel Geral"]["A7"].value, 110)
            self.assertEqual(book["Painel Geral"]["M7"].value, 1)
            self.assertIn("não validado", book["Painel Geral"]["A4"].value)
            self.assertEqual(book["Painel Geral"]["A28"].value, "001")
            self.assertEqual(book["Conciliação por NF"]["A2"].value, "001")
            self.assertEqual(len(book["Painel Geral"]._charts), 1)
            series = book["Painel Geral"]._charts[0].series[0]
            self.assertEqual(series.cat.strRef.strCache.pt[0].v, "Ausências")
            self.assertEqual(series.val.numRef.numCache.pt[0].v, 0)
            book.close()

    def test_active_notes_missing_in_sap_keep_nulls_and_cancelled_notes_never_enter_dashboard(self):
        self.pref.loc[len(self.pref)] = ['005', 'E', 'SIM', 20.]
        # Atualizar a fonte é explícito: o builder não altera os extratos.
        sources = dict(self.sources, Prefeitura=self.pref)
        result = build_overview(sources, self.books)
        detail = result['Conciliação por NF'].set_index('NF')
        self.assertEqual(set(detail.index), {'001','005'})
        self.assertTrue(pd.isna(detail.loc['005', 'Valor SAP']))
        self.assertTrue(pd.isna(detail.loc['005', 'Movimento SAP RV']))
        self.assertTrue(pd.isna(detail.loc['005', 'Dif. Prefeitura - SAP']))

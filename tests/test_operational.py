"""Contratos contábeis da entrega operacional, independentes dos modelos visuais."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from openpyxl import load_workbook

from src.check import build_check
from src.export import MONEY_FORMAT, publish_run
from src.ingestion import read_fs10n
from src.operational import cancellation_review, clean_rows, prepare_operational
from src.overview import OUTPUT, build_overview
from src.report import SAP_COLUMNS, build_report
from src.validation import control_inputs
from src.normalization import clean_columns

ROOT = Path(__file__).resolve().parents[1]


def sample(month=6):
    date = pd.Timestamp(2027, month, 15)
    pref = pd.DataFrame([
        ['001', 'A', 100., 'SIM', '0007'],
        ['002', 'B', 40., 'CANCELADA', '0008'],
    ], columns=['Numero NF', 'Tomador', 'Valor Serviço', 'Nf Ativa', 'Numero RPS'])
    pref['Data NF'] = pref['Data Base NF'] = date
    pref['Campo adicional'] = ' preservado '
    sap = pd.DataFrame([
        ['001', 'RV', -60., '100', '10'], ['001', 'RV', -40., '100', '11'],
        ['999', 'RV', -20., '100', '12'], ['RPS / 8', 'EF', 40., '100', '13'],
        ['002', 'DG', -5., '200', '14'], ['', '', -85., '', ''],
    ], columns=['Referência', 'Tipo de documento', 'Montante em moeda interna', 'Conta', 'Nº documento'])
    sap['Data do documento'] = sap['Data de lançamento'] = date
    sap.loc[5, ['Data do documento', 'Data de lançamento']] = pd.NaT
    sap.attrs['source_rows'] = [4, 5, 6, 7, 8, 10]
    zsd008 = pd.DataFrame('', index=range(3), columns=SAP_COLUMNS)
    zsd008['Nº Nota Fiscal'] = ['001', '001', '002']
    zsd008['Razão Social'] = ['A', 'A', 'CIELO']
    zsd008['Descrição'] = ['Antifraude', 'SETUP', 'PRODUTO NOVO']
    zsd008['Valor Bruto'] = [60., 40., 40.]
    zsd008['Data RPS'] = zsd008['Data Emi NF'] = date
    zsd008['Coluna nova SAP'] = ['x', 'y', 'z']
    sources = dict(Prefeitura=pref, FS10N=sap, ZSD008=zsd008)
    control = control_inputs(sources)
    books = {'Check_Faturamento.xlsx': build_check(pref, sap),
             'Report_Faturamento.xlsx': build_report(pref, zsd008)}
    for book in books.values():
        book['Controle_Entradas'] = control.copy()
    books[OUTPUT] = build_overview(sources, books)
    return books, sources


class OperationalTests(unittest.TestCase):
    def test_estorno_groups_cancelled_and_unmatched_without_losing_duplicate_entries(self):
        books, sources = sample()
        baseline, _ = prepare_operational(books, sources)
        sap = sources["FS10N"]
        for reference, kind, amount, document in [
            ("002", "RV", -40., "15"),
            ("999", "RV", -20., "12"),  # Mesma linha de negócio, outra linha de origem.
            ("0000000000", "RV", -7., "16"),
            ("Diversos 0", "EF", 7., "17"),
        ]:
            row = sap.iloc[0].copy()
            row[["Referência", "Tipo de documento", "Montante em moeda interna", "Nº documento"]] = [reference, kind, amount, document]
            sap.loc[len(sap)] = row
        sap.attrs["source_rows"] = list(range(2, len(sap) + 2))
        zsd = sources["ZSD008"]
        row = zsd.iloc[0].copy()
        row["Nº Nota Fiscal"], row["Valor Bruto"] = "999", 10.
        zsd.loc[len(zsd)] = row
        control = control_inputs(sources)
        books = {"Check_Faturamento.xlsx": build_check(sources["Prefeitura"], sap),
                 "Report_Faturamento.xlsx": build_report(sources["Prefeitura"], zsd)}
        for book in books.values():
            book["Controle_Entradas"] = control.copy()
        books[OUTPUT] = build_overview(sources, books)
        result, _ = prepare_operational(books, sources)
        for filename in ("Check_Faturamento.xlsx", OUTPUT):
            book = result[filename]
            self.assertEqual(len(book["estorno"]), 5)
            self.assertEqual(book["estorno"]["Nº documento"].eq("12").sum(), 2)
            self.assertEqual(book["estorno"]["Referência"].eq("002").sum(), 2)
            zeros = book["substituição"].query("Fonte == 'FS10N'")
            self.assertEqual(zeros["Referência"].tolist(), ["0000000000", "Diversos 0"])
            self.assertEqual(len(book["Linhas SAP para Revisão"]), 1)
            self.assertNotIn("", book["estorno"]["Nº documento"].tolist())
            for old in ("FS10N Sem Prefeitura", "FS10N Canceladas", "RV sem referência", "RV_Sem_Prefeitura_Ativa"):
                self.assertNotIn(old, book)
        self.assertEqual(result["Report_Faturamento.xlsx"]["substituição"]["Nº Nota Fiscal"].tolist(), ["999"])
        self.assertEqual(len(result[OUTPUT]["substituição"]), 3)
        for name in ("Check_Faturamento.xlsx", "Report_Faturamento.xlsx"):
            pd.testing.assert_series_equal(result[name]["SAP x Prefeitura"]["Valor"], books[name]["SAP x Prefeitura"]["Valor"])

    def test_only_zero_and_diversos_zero_references_are_substitutions(self):
        from src.operational import _substitution_reference
        refs = pd.DataFrame({"Referência": ["0000000000", "0", 0, 0.0, "Diversos 0", "DIVERSOS 000", "Diversos 10", "00123", "", "ABC0", "12 / 34", None]})
        self.assertEqual(_substitution_reference(refs).tolist(),
                         [True, True, True, True, True, True, False, False, False, False, False, False])

    def test_old_and_current_source_headers_are_accepted_with_sap_output_names(self):
        for header in ('Fatura Billing', 'Fatura billing', 'Fatura SAP'):
            frame = clean_columns(pd.DataFrame({header: ['00001']}))
            self.assertEqual(frame.columns.tolist(), ['Fatura SAP'])
            self.assertEqual(frame.iloc[0, 0], '00001')
    def test_sections_preserve_source_records_and_partition_sap(self):
        books, sources = sample()
        result, metadata = prepare_operational(books, sources)
        check, report = result['Check_Faturamento.xlsx'], result['Report_Faturamento.xlsx']
        self.assertTrue(all(next(iter(book)) == 'Insights' for book in result.values()))
        self.assertEqual(len(check['Notas emitidas - Razão']), 2)
        self.assertEqual(len(books['Check_Faturamento.xlsx']['Notas Emitidas Razao']), 2)
        self.assertEqual(len(check['Estornadas - Razão']), 1)
        self.assertEqual(len(check['Nota Débito']), 1)
        self.assertEqual(len(check['Prefeitura completo canceladas']), 1)
        self.assertTrue(check['Reclassificações - Ok'].empty)
        self.assertEqual(report['ZSD008 Completo']['Coluna nova SAP'].tolist(), ['x', 'y', 'z'])
        self.assertEqual(check['Prefeitura - Notas emitidas']['Numero NF'].tolist(), ['001'])
        self.assertEqual(check['Prefeitura - Notas emitidas']['Campo adicional'].tolist(), ['preservado'])
        self.assertEqual(check['Notas emitidas - Razão']['Linha Origem'].tolist(), [4, 5])
        # All money remains traceable, including the unidentified row, without counting it twice.
        movement = check['BALANCETE']['Valor'].sum()
        review = check['Linhas SAP para Revisão']['Montante em moeda interna'].sum()
        self.assertEqual(movement, -85.)
        self.assertEqual(movement + review, sources['FS10N']['Montante em moeda interna'].sum())
        self.assertEqual(metadata['sap_review_rows'], 1)
        self.assertEqual(result[OUTPUT]['Movimento por conta']['Valor'].sum(), movement)

    def test_account_mapping_never_loses_or_multiplies_unknown_products(self):
        books, sources = sample()
        result, _ = prepare_operational(books, sources)
        report = result['Report_Faturamento.xlsx']
        self.assertAlmostEqual(report['Análise']['Valor'].sum(), 100.)
        self.assertEqual(report['Análise']['Linhas'].sum(), 2)
        self.assertNotIn('PRODUTO NOVO', report['Produtos sem Mapeamento']['Descrição'].tolist())
        self.assertIn('PRODUTO NOVO', report['ZSD008 Canceladas']['Descrição'].tolist())
        self.assertEqual(len(report['AntiFraude']), 1)
        self.assertEqual(len(report['Setup']), 1)
        self.assertEqual(len(report['Contratos Cielo']), 0)

    def test_overview_totals_are_distinct_from_reconciliation_scope(self):
        books, sources = sample()
        result, _ = prepare_operational(books, sources)
        insights = result[OUTPUT]['Insights'].set_index('Indicador')
        self.assertTrue(insights.index.is_unique)
        self.assertEqual(insights.loc['ZSD008 valor total — NFs ativas', 'Valor'], 100.)
        self.assertEqual(insights.loc['Prefeitura valor total — NFs ativas', 'Valor'], 100.)
        self.assertEqual(insights.loc['FS10N valor total — RV conciliados (absoluto)', 'Valor'], 100.)
        self.assertEqual(insights.loc['Qtd NFs ativas da Prefeitura', 'Quantidade'], 1)
        self.assertEqual(str(insights['Quantidade'].dtype), 'Int64')
        self.assertTrue(pd.isna(insights.loc['Qtd NFs ativas da Prefeitura', 'Valor']))

    def test_split_variants_use_existing_split_account_and_preserve_source_description(self):
        books, sources = sample()
        sources['ZSD008']['Descrição'] = ['STELO - Split de Pagamento BAU BC', 'stelo - split novo', 'PRODUTO NOVO']
        result, _ = prepare_operational(books, sources)
        report = result['Report_Faturamento.xlsx']
        self.assertEqual(report['Notas Emitidas']['Produto'].tolist(), ['Split', 'Split'])
        split = report['Análise'][report['Análise']['Produto'].eq('Split')]
        self.assertEqual(set(split['Conta Contábil']), {'4101012535'})
        self.assertEqual(split['Valor'].sum(), 100.)
        self.assertEqual(report['Notas Emitidas'].iloc[0]['Descrição'], 'STELO - Split de Pagamento BAU BC')
        self.assertEqual(report['ZSD008 Canceladas']['Descrição'].tolist(), ['PRODUTO NOVO'])

    def test_june_through_november_and_mixed_months_use_actual_dates(self):
        for month in range(6, 12):
            with self.subTest(month=month):
                books, sources = sample(month)
                # The amount-only footer has no date and does not invalidate document scope.
                control_inputs(sources, competence=f'2027-{month:02}', date_basis='competencia')
                result, _ = prepare_operational(books, sources)
                monthly = result['Report_Faturamento.xlsx']['Receita por Mês']
                self.assertEqual(set(monthly['Mês']), {f'2027-{month:02}'})
                self.assertEqual(monthly['Valor'].sum(), 100.)
                self.assertNotIn('2024', ' '.join(result['Report_Faturamento.xlsx']))
        sources['ZSD008'].loc[0, 'Data RPS'] = pd.Timestamp('2027-06-15')
        result, _ = prepare_operational(books, sources)
        self.assertEqual(set(result['Report_Faturamento.xlsx']['Receita por Mês']['Mês']), {'2027-06', '2027-11'})
        with self.assertRaisesRegex(ValueError, 'fora de 2027-11'):
            control_inputs(sources, competence='2027-11', date_basis='competencia')

    def test_cancelled_candidates_require_unambiguous_full_tokens(self):
        cancelled = pd.DataFrame([
            ['10', '0007', 100.], ['20', '0008', 20.], ['30', '0008', 30.], ['40', '0009', 40.],
        ], columns=['Numero NF', 'Numero RPS', 'Valor Serviço'])
        candidates = pd.DataFrame([
            ['RPS / 7', -100.], ['110', -20.], ['ABC10', -20.], ['RPS / 8', -50.],
            ['10 / 40', -140.], ['sem referência', -40.],
        ], columns=['Referência', 'Montante em moeda interna'])
        review, rows = cancellation_review(cancelled, candidates)
        self.assertEqual(rows['NF Candidata'].tolist(), ['10', '', '', '', '', ''])
        self.assertEqual(rows.loc[3:4, 'Método Referência'].tolist(), ['AMBÍGUO', 'AMBÍGUO'])
        self.assertIn('REVISÃO FISCAL PENDENTE', review.iloc[0]['Situação'])
        self.assertTrue(review.iloc[1:]['Valor SAP candidato'].isna().all())
        self.assertTrue(review.iloc[1:]['Diferença para revisão'].isna().all())

    def test_cancelled_duplicate_records_are_grouped_only_in_review(self):
        cancelled = pd.DataFrame([['10', 30.], ['10', 70.]], columns=['Numero NF', 'Valor Serviço'])
        candidate = pd.DataFrame([['10', -100.]], columns=['Referência', 'Montante em moeda interna'])
        review, _ = cancellation_review(cancelled, candidate)
        self.assertEqual(len(review), 1)
        self.assertEqual(review.iloc[0]['Valor Serviço'], 100.)
        empty_review, empty_rows = cancellation_review(cancelled.iloc[:0], candidate.iloc[:0])
        self.assertTrue(empty_review.empty)
        self.assertTrue(empty_rows.empty)

    def test_dates_preserve_invalid_original_and_identifiers_remain_text(self):
        original = pd.DataFrame({'Numero NF': ['00010'], 'Data NF': ['invalida']})
        cleaned = clean_rows(original, 'Prefeitura')
        self.assertTrue(pd.isna(cleaned.iloc[0]['Data NF']))
        self.assertEqual(cleaned.iloc[0]['Data NF - original inválido'], 'invalida')
        self.assertEqual(cleaned.iloc[0]['Numero NF'], '00010')
        self.assertEqual(original.iloc[0]['Data NF'], 'invalida')

    def test_shifted_header_and_blank_lines_keep_excel_source_row(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            path = Path(directory) / 'sap.xlsx'
            frame = pd.DataFrame([
                ['Extrato', None, None],
                ['Referência', 'Tipo de documento', 'Montante em moeda interna'],
                ['00010', 'RV', -10], [None, None, None], ['00020', 'EF', 10],
            ])
            frame.to_excel(path, index=False, header=False)
            read = read_fs10n(path)
            self.assertEqual(read.attrs['source_rows'], [3, 5])
            self.assertEqual(read.attrs['blank_rows_removed'], 1)
            self.assertEqual(clean_rows(read, 'FS10N')['Linha Origem'].tolist(), [3, 5])

    def test_default_bot_alias_exports_three_data_books_without_templates(self):
        books, sources = sample()
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            with patch('src.model_export.export_model', side_effect=AssertionError('template used')), \
                 patch('src.overview_export.export_overview', side_effect=AssertionError('template used')):
                paths = publish_run(books, Path(directory), layout='modelo', layout_sources=sources)
            self.assertEqual({p.name for p in paths}, set(books))
            manifest = json.loads((paths[0].parent / 'manifest.json').read_text(encoding='utf-8'))
            self.assertIn('account_mapping', manifest['inputs_and_rules']['operational'])
            for path in paths:
                workbook = load_workbook(path)
                self.assertEqual(workbook.sheetnames[0], 'Insights')
                self.assertEqual(manifest['outputs'][path.name]['layout'], 'dados')
                insights = workbook['Insights']
                header = {cell.value: cell.column for cell in insights[1]}
                for row in insights.iter_rows(min_row=2):
                    count, money = row[header['Quantidade']-1], row[header['Valor']-1]
                    if count.value is not None:
                        self.assertEqual(count.data_type, 'n')
                        self.assertEqual(count.value, int(count.value))
                        self.assertEqual(count.number_format, '#,##0')
                    if money.value is not None:
                        self.assertEqual(money.number_format, MONEY_FORMAT)
                if 'SAP x Prefeitura' in workbook:
                    summary = workbook['SAP x Prefeitura']
                    for _, value, unit in summary.iter_rows(min_row=2):
                        self.assertEqual(value.number_format, '#,##0' if unit.value == 'Quantidade' else MONEY_FORMAT)
                for sheet in workbook:
                    self.assertFalse(sheet._images)
                    self.assertFalse(sheet._charts)
                    self.assertNotIn('billing', sheet.title.lower())
                    for row in sheet.iter_rows():
                        for cell in row:
                            if isinstance(cell.value, str):
                                self.assertNotIn('billing', cell.value.lower())
                    self.assertEqual(sheet.sheet_state, 'hidden' if sheet.title in {'Controle_Entradas', 'Controle das fontes'} else 'visible')
                workbook.close()


if __name__ == '__main__':
    unittest.main()

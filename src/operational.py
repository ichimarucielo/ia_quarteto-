"""Abas contábeis operacionais: dados limpos e resumos, sem imagens ou modelos Excel."""

import hashlib
import io
import os
from pathlib import Path
import re
import unicodedata

import pandas as pd

from src.normalization import cancelled_status, normalize_nf, normalize_status, normalize_tax_id, valid_nf
from src.validation import parse_dates, sap_document_mask
from src.reconciliation import active_scope

ROOT = Path(__file__).resolve().parents[1]
MAPPING = ROOT / "config/platform_accounts.csv"
IDENTIFIERS = {"Numero NF", "Numero RPS", "Numerp RPS", "NF Substituida por", "Nº Nota Fiscal",
               "N° RPS", "Referência", "Nº documento", "Conta", "Fatura SAP", "Substituição",
               "Cliente", "Documento SD", "Ordem Venda", "Código de Autenticidade", "Chave de acesso da NFS-e"}


def _text(value):
    text = unicodedata.normalize("NFKD", "" if pd.isna(value) else str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", text).strip().casefold()


def clean_rows(frame: pd.DataFrame, source: str) -> pd.DataFrame:
    """Mantém todas as colunas e uma linha por registro de origem, sem deduplicação."""
    result = frame.copy()
    result.attrs = {}
    for column in result:
        if column in IDENTIFIERS:
            result[column] = normalize_nf(result[column])
        elif column == "CNPJ":
            result[column] = normalize_tax_id(result[column])
        elif str(column).startswith("Data "):
            original = result[column].copy()
            result[column] = parse_dates(original)
            invalid = result[column].isna() & original.notna() & original.astype(str).str.strip().ne("")
            if invalid.any():
                result[f"{column} - original inválido"] = original.where(invalid)
        elif pd.api.types.is_string_dtype(result[column]) or result[column].dtype == object:
            result[column] = result[column].map(lambda value: value.strip() if isinstance(value, str) else value)
    for column in ("Nf Ativa", "Tipo de documento"):
        if column in result:
            result[column] = normalize_status(result[column])
    result["Fonte"] = source
    result["Linha Origem"] = frame.attrs.get("source_rows", list(range(2, len(frame) + 2)))
    return result


def _summary(frame, keys, amount, nf=None):
    columns = [*keys, "Linhas", "NFs", "Valor"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    prepared = frame.copy()
    for key in keys:
        if key not in prepared:
            prepared[key] = "NÃO INFORMADO"
        prepared[key] = prepared[key].fillna("NÃO INFORMADO").replace("", "NÃO INFORMADO")
    prepared["_nf"] = normalize_nf(prepared[nf]) if nf and nf in prepared else ""
    result = prepared.groupby(keys, dropna=False, as_index=False).agg(
        Linhas=(amount, "size"), NFs=("_nf", lambda values: values[values.ne("")].nunique()),
        Valor=(amount, "sum"),
    )
    return result[columns]


def _monthly(frame, amount, nf, *, alternatives):
    prepared = frame.copy()
    date_column = next((name for name in alternatives if name in prepared), None)
    if date_column:
        prepared["Mês"] = parse_dates(prepared[date_column]).dt.strftime("%Y-%m").fillna("DATA NÃO INFORMADA")
        prepared["Critério"] = date_column
    elif "Período" in prepared:
        values = normalize_nf(prepared["Período"])
        prepared["Mês"] = values.where(values.str.fullmatch(r"\d{6}"), "PERÍODO NÃO INFORMADO")
        prepared["Critério"] = "Período SAP"
    else:
        prepared["Mês"], prepared["Critério"] = "DATA NÃO INFORMADA", "Ausente"
    return _summary(prepared, ["Mês", "Critério", "Descrição"], amount, nf)


def _accounts(zsd008):
    mapping_path = Path(os.environ.get("QUARTETO_MAPPING", MAPPING))
    snapshot = mapping_path.read_bytes()
    mapping = pd.read_csv(io.BytesIO(snapshot), sep=";", dtype=str, encoding="utf-8-sig")
    if set(mapping) != {"Conta", "Descrição Conta", "Plataforma"}:
        raise ValueError("Mapeamento de contas/plataformas com colunas inválidas")
    mapping["_platform"] = mapping["Plataforma"].map(_text)
    if mapping["_platform"].duplicated().any():
        raise ValueError("Plataforma duplicada no mapeamento contábil")
    mapping = mapping.rename(columns={"Conta": "_conta_map", "Descrição Conta": "_descricao_map", "Plataforma": "_plataforma_map"})
    platforms = zsd008["Descrição"].fillna("").map(_text)
    split = platforms.str.match(r"^stelo\s*-\s*split\b")
    products = zsd008["Descrição"].where(~split, "Split")
    platforms = platforms.where(~split, _text("STELO - Split de Pagamento"))
    result = zsd008.assign(Produto=products, _platform=platforms).merge(
        mapping, how="left", on="_platform", validate="many_to_one", sort=False,
    ).drop(columns="_platform")
    result["Conta Contábil"] = result["_conta_map"]
    if "Conta" in zsd008:
        observed = normalize_nf(result["Conta"])
        result["Conta Contábil"] = observed.where(observed.ne(""), result["Conta Contábil"])
    result["Descrição Conta"] = result["_descricao_map"]
    result["Plataforma Mapeada"] = result["_plataforma_map"]
    result["Mapeamento"] = result["Conta Contábil"].notna().map({True: "MAPEADO", False: "SEM MAPEAMENTO"})
    for column in ("Conta Contábil", "Descrição Conta", "Plataforma Mapeada"):
        result[column] = result[column].fillna("SEM MAPEAMENTO")
    result = result.drop(columns=["_conta_map", "_descricao_map", "_plataforma_map"])
    return result, {"path": "config/platform_accounts.csv" if mapping_path == MAPPING else "external",
                    "sha256": hashlib.sha256(snapshot).hexdigest(), "rows": len(mapping)}


def _annotate_rv(rv, prefeitura):
    notes = prefeitura.assign(_nf=normalize_nf(prefeitura["Numero NF"])).groupby("_nf").agg({
        "Nf Ativa": "first", "Valor Serviço": "sum",
    })
    result = rv.copy()
    keys = normalize_nf(result["Referência"])
    result["NF Prefeitura"] = keys.where(keys.isin(notes.index))
    result["Status Prefeitura"] = keys.map(notes["Nf Ativa"])
    result["Valor Prefeitura NF (não somar)"] = keys.map(notes["Valor Serviço"])
    result["Conferência"] = "SEM CORRESPONDÊNCIA EXATA NA PREFEITURA"
    result.loc[keys.isin(notes.index), "Conferência"] = "NF LOCALIZADA NA PREFEITURA"
    result.loc[~valid_nf(result["Referência"]), "Conferência"] = "REFERÊNCIA INVÁLIDA OU COMPOSTA: REVISAR"
    return result


def cancellation_review(cancelled, candidates):
    """Associação por tokens completos de NF/RPS; ambiguidades não são aprovadas."""
    rps_column = next((name for name in ("Numero RPS", "Numerp RPS") if name in cancelled), None)
    nf_lookup = {key: key for key in normalize_nf(cancelled["Numero NF"])}
    rps_lookup = {}
    if rps_column:
        for nf, rps in zip(normalize_nf(cancelled["Numero NF"]), normalize_nf(cancelled[rps_column])):
            if rps.isdigit() and int(rps) != 0:
                rps_lookup.setdefault(str(int(rps)), set()).add(nf)
    rows = candidates.copy()
    assignments, methods = [], []
    for reference in normalize_nf(rows["Referência"]):
        tokens = re.findall(r"(?<![0-9A-Za-z])\d+(?![0-9A-Za-z])", reference)
        # Uma referência como RPS / NF é aceita somente se apontar para uma única NF.
        nfs, matches = set(), set()
        for token in tokens:
            if token in nf_lookup:
                nfs.add(token)
                matches.add("NF")
            if token.isdigit() and str(int(token)) in rps_lookup:
                nfs.update(rps_lookup[str(int(token))])
                matches.add("RPS")
        assignments.append(next(iter(nfs)) if len(nfs) == 1 else "")
        methods.append("AMBÍGUO" if len(nfs) > 1 else "+".join(sorted(matches)) if nfs else "SEM CANDIDATO")
    rows["NF Candidata"], rows["Método Referência"] = assignments, methods
    rows["Situação"] = "CANDIDATO: NÃO REPRESENTA CONFIRMAÇÃO DE ESTORNO"
    assigned = rows[rows["NF Candidata"].ne("")]
    totals = assigned.groupby("NF Candidata")["Montante em moeda interna"].sum()
    counts = assigned.groupby("NF Candidata").size()
    columns = {column: "first" for column in cancelled.columns}
    columns["Valor Serviço"] = "sum"
    review = cancelled.assign(_nf=normalize_nf(cancelled["Numero NF"])).groupby("_nf", as_index=False).agg(columns).drop(columns="_nf")
    keys = normalize_nf(review["Numero NF"])
    review["Linhas SAP candidatas"] = keys.map(counts).fillna(0).astype(int)
    review["Valor SAP candidato"] = keys.map(totals)
    review["Diferença para revisão"] = (review["Valor Serviço"] - review["Valor SAP candidato"].abs()).round(2)
    review["Situação"] = "SEM CANDIDATO POR NF/RPS NESTE EXTRATO"
    found = review["Linhas SAP candidatas"].gt(0)
    review.loc[found, "Situação"] = "REFERÊNCIA LOCALIZADA: VALOR DIVERGENTE"
    compatible = found & review["Diferença para revisão"].abs().le(0.01)
    review.loc[compatible, "Situação"] = "REFERÊNCIA E VALOR COMPATÍVEIS: REVISÃO FISCAL PENDENTE"
    return review, rows


def _insights(summary, sections, observations):
    rows = [{"Grupo": "Conciliação", "Indicador": row["Indicador"],
             "Quantidade": row["Valor"] if row["Indicador"].startswith("Qtd") else None,
             "Valor": None if row["Indicador"].startswith("Qtd") else row["Valor"], "Observação": ""}
            for row in summary.to_dict("records")]
    for name, frame, amount, note in sections:
        rows.append({"Grupo": "Abas operacionais", "Indicador": name, "Quantidade": len(frame),
                     "Valor": float(frame[amount].sum()) if amount and not frame.empty else None,
                     "Observação": note})
    rows.extend({"Grupo": "Escopo", "Indicador": name, "Quantidade": None,
                 "Valor": None, "Observação": value} for name, value in observations)
    result = pd.DataFrame(rows, columns=["Grupo", "Indicador", "Quantidade", "Valor", "Observação"])
    result["Quantidade"] = result["Quantidade"].astype("Int64")
    return result


def _named_summary(summary, source):
    """Nomes de apresentação preservam o recorte e os valores da conciliação."""
    result = summary.copy()
    names = {
        "Saldo Prefeitura": "Prefeitura valor total — NFs ativas",
        "Saldo SAP": "FS10N valor total — RV conciliados (absoluto)" if source == "FS10N" else "ZSD008 valor total — NFs ativas",
        "Diferença": "Diferença Prefeitura ativa - FS10N RV conciliados" if source == "FS10N" else "Diferença Prefeitura ativa - ZSD008",
    }
    result["Indicador"] = result["Indicador"].map(lambda label: names.get(label, label))
    result["Unidade"] = result["Indicador"].map(lambda label: "Quantidade" if label.startswith("Qtd") else "R$")
    return result


def _substitution_reference(frame):
    references = normalize_nf(frame["Referência"]).map(_text)
    return references.str.fullmatch(r"(?:0+|diversos\s+0+)(?:[.,]0+)?", na=False)


def _review_sheet_names(workbooks, sap):
    """Agrupa as abas solicitadas, preservando cada registro e os saldos conciliados."""
    check = workbooks["Check_Faturamento.xlsx"]
    # Os dois recortes são disjuntos. Não deduplicar: lançamentos iguais podem ser reais.
    reversal_rows = pd.concat([check["FS10N Sem Prefeitura"], check["FS10N Canceladas"]])
    reversal_rows = reversal_rows[~_substitution_reference(reversal_rows)].sort_index(kind="stable")
    zero_references = sap[_substitution_reference(sap)].copy()
    review = sap[~sap_document_mask(sap)].copy()
    aliases = {"FS10N Sem Prefeitura": "estorno",
               "ZSD008 Sem Prefeitura": "substituição",
               "SAP_Sem_Prefeitura": "substituição"}
    removed = {"FS10N Canceladas", "RV sem referência", "RV_Sem_Prefeitura_Ativa"}
    for filename, book in workbooks.items():
        renamed = {aliases.get(name, name): frame for name, frame in book.items() if name not in removed}
        if "estorno" in renamed:
            renamed["estorno"] = reversal_rows.copy()
            parts = []
            if "substituição" in renamed:
                parts.append(renamed["substituição"].assign(Fonte="ZSD008"))
            parts.append(zero_references)
            renamed["substituição"] = pd.concat(parts, ignore_index=True, sort=False)
            if "Linhas SAP para Revisão" not in renamed:
                renamed["Linhas SAP para Revisão"] = review.copy()
        workbooks[filename] = renamed


def prepare_operational(workbooks, sources):
    pref = clean_rows(sources["Prefeitura"], "Prefeitura")
    sap = clean_rows(sources["FS10N"], "FS10N")
    zsd008 = clean_rows(sources["ZSD008"], "ZSD008")
    active = pref[normalize_status(pref["Nf Ativa"]).eq("SIM")].copy()
    cancelled = pref[cancelled_status(pref["Nf Ativa"])].copy()
    documented = sap_document_mask(sap)
    documents, unidentified = sap[documented].copy(), sap[~documented].copy()
    unidentified["Motivo"] = "SEM IDENTIFICAÇÃO DOCUMENTAL: não somado aos movimentos por conta; revisar total/rodapé ou dado incompleto"
    types = normalize_status(documents["Tipo de documento"])
    _, active_documents, cancelled_documents, unknown_documents = active_scope(pref, documents, "Referência")
    rv = _annotate_rv(active_documents[normalize_status(active_documents["Tipo de documento"]).eq("RV")], active)
    ef, dg = documents[types.eq("EF")].copy(), documents[types.eq("DG")].copy()
    texts = documents["Texto"].fillna("").astype(str) if "Texto" in documents else pd.Series("", index=documents.index)
    candidates = documents[types.isin({"EF", "DG"}) | (types.eq("DZ") & texts.str.contains(r"\bcancel", case=False, regex=True))].copy()
    cancellation, cancellation_rows = cancellation_review(cancelled, candidates)
    movements = _summary(documents, ["Conta", "Tipo de documento"], "Montante em moeda interna", "Referência")
    movements["Natureza"] = "MOVIMENTO DO EXTRATO: NÃO CONTÉM SALDOS INICIAL/FINAL"
    mapped, mapping_record = _accounts(zsd008)
    zsd008["Produto"] = mapped["Produto"].to_numpy()
    complete_zsd008 = zsd008.copy()
    _, zsd008, cancelled_zsd008, unknown_zsd008 = active_scope(pref, zsd008, "Nº Nota Fiscal")
    mapped = mapped[normalize_nf(mapped["Nº Nota Fiscal"]).isin(normalize_nf(active["Numero NF"]))].copy()
    analysis = _summary(mapped, ["Conta Contábil", "Descrição Conta", "Produto", "Descrição", "Mapeamento"], "Valor Bruto", "Nº Nota Fiscal")
    unknown = mapped[mapped["Mapeamento"].eq("SEM MAPEAMENTO")].copy()
    setup = zsd008[zsd008["Descrição"].fillna("").map(_text).str.contains("setup", regex=False)].copy()
    cielo = zsd008[zsd008["Razão Social"].fillna("").map(_text).str.contains("cielo", regex=False)].copy()
    antifraud = zsd008[zsd008["Descrição"].fillna("").map(_text).str.contains("antifraude", regex=False)].copy()
    compact_columns = [column for column in ("Numero NF", "Numero RPS", "Numerp RPS", "Data NF", "Data Base NF", "Tomador", "CNPJ", "Valor Serviço", "Nf Ativa", "NF Substituida por", "Fonte", "Linha Origem") if column in cancelled]
    observations = [("Histórico", "Somente dados dos arquivos recebidos; meses não fornecidos não são inventados."),
                    ("Cancelamentos", "NF/RPS e valor geram candidatos para revisão; não comprovam aprovação fiscal."),
                    ("BALANCETE", "Movimento dos documentos FS10N por conta/tipo; saldos inicial/final não fornecidos."),
                    ("Reclassificações", "Sem fonte de ajustes aprovados; aba Reclassificações - Ok permanece vazia."),
                    ("Linhas SAP para revisão", f"{len(unidentified)} linhas sem identificação documental, mantidas em aba própria.")]
    observations.append(("Regra das comparações", "Somente NFs ativas na Prefeitura e referências exatas nas fontes SAP. Canceladas e SAP sem Prefeitura estão separados e não compõem os saldos comparados."))
    check = workbooks["Check_Faturamento.xlsx"]
    report = workbooks["Report_Faturamento.xlsx"]
    check_summary = _named_summary(check["SAP x Prefeitura"], "FS10N")
    report_summary = _named_summary(report["SAP x Prefeitura"], "ZSD008")
    execution = check["Controle_Entradas"].attrs.get("execution", {})
    observations.append(("Recorte mensal", (
        f"Validado: {execution['competence']}; critério {execution.get('date_basis')}."
        if execution.get("period_validated") else
        "Não validado: todos os registros recebidos foram mantidos. O nome do arquivo não define o mês."
    )))
    coverage = []
    for name, frame, column in (("Prefeitura", pref, "Data NF"),
                                ("FS10N documental", documents, "Data de lançamento"),
                                ("ZSD008", zsd008, "Data RPS")):
        if column in frame:
            dates = parse_dates(frame[column])
            valid = dates.dropna()
            span = f"{valid.min():%d/%m/%Y} a {valid.max():%d/%m/%Y}" if not valid.empty else "sem datas válidas"
            coverage.append((f"Datas recebidas: {name}", f"{column}: {span}; {int(dates.isna().sum())} datas inválidas/ausentes."))
    check_sections = [
        ("Prefeitura - Notas emitidas", active, "Valor Serviço", "Notas ativas do arquivo Prefeitura."),
        ("Prefeitura completo canceladas", cancelled, "Valor Serviço", "Todas as colunas das canceladas recebidas; sem histórico externo."),
        ("Notas emitidas - Razão", rv, "Montante em moeda interna", "Somente RV de NFs ativas da Prefeitura. Valor Prefeitura por NF é referência repetida: não somar essa coluna."),
        ("Estornadas - Razão", ef, "Montante em moeda interna", "Todos os EF recebidos; sem inferir confirmação fiscal."),
        ("Nota Débito", dg, "Montante em moeda interna", "Todos os DG recebidos."),
        ("Cancelamento NF", cancellation, "Valor Serviço", "Uma linha por nota cancelada recebida, com revisão de NF/RPS."),
    ]
    check_book = {
        "Insights": _insights(check_summary, [check_sections[0], check_sections[2]], observations + coverage),
        "SAP x Prefeitura": check_summary,
        **{name: frame for name, frame, _, _ in check_sections[:5]},
        "BALANCETE": movements.copy(),
        "Cancelamento NF": cancellation,
        "Cancelamento NFs": cancellation_rows,
        "Prefeitura - Canceladas": cancelled[compact_columns].copy(),
        "Reclassificações - Ok": pd.DataFrame(columns=["Nº documento", "Conta", "Valor", "Aprovação", "Responsável"]),
        "Resumo por Tipo": _summary(documents, ["Tipo de documento"], "Montante em moeda interna", "Referência"),
        "Linhas SAP para Revisão": unidentified,
        "Excecoes": check["Excecoes"].copy(),
        "Divergencias_Valor": check["Divergencias_Valor"].copy(),
        "RV_Sem_Prefeitura_Ativa": check["RV_Sem_Prefeitura_Ativa"].copy(),
        "FS10N Completo": sap.copy(),
        "FS10N Canceladas": cancelled_documents,
        "FS10N Sem Prefeitura": unknown_documents,
        "Controle_Entradas": check["Controle_Entradas"].copy(),
    }
    report_sections = [
        ("Notas Emitidas", zsd008, "Valor Bruto", "ZSD008 de NFs ativas na Prefeitura, com todas as colunas recebidas."),
        ("Setup", setup, "Valor Bruto", "Descrição contém SETUP."),
        ("Contratos Cielo", cielo, "Valor Bruto", "Razão social contém CIELO; não é exceção automática."),
        ("Produtos sem Mapeamento", unknown, "Valor Bruto", "Mantidos no ZSD008 e na Análise; exigir revisão do cadastro contábil."),
    ]
    report_book = {
        "Insights": _insights(report_summary, report_sections, observations[:3] + observations[-2:] + coverage),
        "Análise": analysis,
        "SAP x Prefeitura": report_summary,
        "Notas Emitidas": zsd008,
        "ZSD008 Completo": complete_zsd008,
        "ZSD008 Canceladas": cancelled_zsd008,
        "SAP_Sem_Prefeitura": unknown_zsd008,
        "Setup": setup,
        "Contratos Cielo": cielo,
        "BALANCETE": movements.copy(),
        "Receita por Mês": _monthly(zsd008, "Valor Bruto", "Nº Nota Fiscal", alternatives=("Data RPS", "Data Emi NF", "Data Emissão")),
        "AntiFraude": antifraud,
        "Resumo por Cliente": _summary(zsd008, ["Razão Social"], "Valor Bruto", "Nº Nota Fiscal"),
        "Produtos sem Mapeamento": unknown,
        **{name: report[name].copy() for name in ("Nao_Conciliadas", "Divergencias_Valor", "Canceladas_SAP", "Cadastro_Divergente", "Controle_Entradas")},
    }
    result = {"Check_Faturamento.xlsx": check_book, "Report_Faturamento.xlsx": report_book}
    for name, book in workbooks.items():
        if name not in result:
            metrics = book["Métricas"].set_index("Indicador")["Valor"]
            general = pd.DataFrame([
                ("ZSD008 valor total — NFs ativas", zsd008["Valor Bruto"].sum()),
                ("Prefeitura valor total — NFs ativas", active["Valor Serviço"].sum()),
                ("FS10N valor total — RV conciliados (absoluto)", metrics["SAP — RV do Check (absoluto da soma)"]),
                ("Diferença Prefeitura ativa - ZSD008", active["Valor Serviço"].sum() - zsd008["Valor Bruto"].sum()),
                ("Diferença Prefeitura ativa - FS10N RV conciliados", metrics["Diferença Prefeitura ativa - SAP Check"]),
            ], columns=["Indicador", "Valor"])
            for label, old in (("Qtd NFs únicas com alerta", "NFs únicas com alerta"),
                               ("Qtd NFs ativas da Prefeitura", "NFs únicas nas três fontes")):
                general.loc[len(general)] = [label, metrics[old]]
            notes = [("Regra das comparações", "Somente NFs ativas na Prefeitura. Canceladas e SAP sem Prefeitura permanecem em abas separadas."),
                     ("FS10N RV conciliados", "Absoluto da soma somente dos RV com NF exata na Prefeitura ativa. Não é o total da FS10N."),
                     ("NFs ativas", "Todas as NFs ativas da Prefeitura, incluindo as sem correspondência SAP; ausência não vira valor zero.")]
            result[name] = {"Insights": _insights(general, [], notes + coverage), **{key: frame.copy() for key, frame in book.items() if key != "Métricas"}}
            if "Movimento por conta" in result[name]:
                result[name]["Movimento por conta"] = movements.copy()
    _review_sheet_names(result, sap)
    for book in result.values():
        for frame in book.values():
            frame.attrs = {}
    return result, {"comparison_scope": "prefeitura_active_exact_nf_only", "account_mapping": mapping_record, "sap_document_rows": len(documents),
                    "sap_review_rows": len(unidentified), "cancellation_rule": "full_tokens_nf_rps_no_fiscal_approval"}

"""Contratos das entradas e controles de qualidade e cobertura do fechamento."""

import re

import pandas as pd

from src.normalization import normalize_nf, normalize_status, normalize_tax_id, valid_nf

BILLING_COLUMNS = [
    "Razão Social", "CNPJ", "Descrição", "Nº Nota Fiscal", "N° RPS", "Fatura Billing",
    "Data RPS", "Valor Bruto", "Período", "Data Vencimento", "Discriminação",
    "Link  NFS-e", "Link  Boleto", "Qtde Transação", "Preço Unitário", "Substituição",
]
REQUIRED_COLUMNS = {
    "Prefeitura": {"Numero NF", "Tomador", "Valor Serviço", "Nf Ativa"},
    "FS10N": {"Referência", "Tipo de documento", "Montante em moeda interna"},
    "ZSD008": set(BILLING_COLUMNS),
}
DATE_COLUMNS = {
    "Prefeitura": {"emissao": "Data NF", "competencia": "Data Base NF"},
    "FS10N": {"emissao": "Data do documento", "competencia": "Data de lançamento"},
    "ZSD008": {"emissao": "Data Emi NF", "competencia": "Data RPS"},
}


def validate_layout(dataframe: pd.DataFrame, source: str) -> None:
    missing = sorted(REQUIRED_COLUMNS[source] - set(dataframe.columns))
    repeated = dataframe.columns[dataframe.columns.duplicated()].tolist()
    # pandas pode renomear automaticamente um cabeçalho duplicado para Campo.1.
    repeated.extend(f"{column}.1" for column in REQUIRED_COLUMNS[source]
                    if f"{column}.1" in dataframe.columns)
    if missing or repeated:
        raise ValueError(f"{source}: colunas obrigatórias ausentes: {missing}; repetidas: {repeated}")
    if dataframe.empty:
        raise ValueError(f"{source}: arquivo sem registros")


def validate_keys(dataframe: pd.DataFrame, key: str, source: str) -> None:
    invalid = ~valid_nf(dataframe[key])
    if invalid.any():
        sample = dataframe.loc[invalid, key].head(3).astype(str).tolist()
        raise ValueError(f"{source}: {int(invalid.sum())} NFs inválidas em {key}: {sample}")
    keys = normalize_nf(dataframe[key])
    for column in ("CNPJ", "Nf Ativa"):
        if column not in dataframe:
            continue
        values = normalize_status(dataframe[column])
        if column == "CNPJ":
            values = normalize_tax_id(dataframe[column]).replace("", pd.NA)
        else:
            unknown = ~values.isin({"SIM", "CANCELADA", "CANCELADO"})
            if unknown.any():
                raise ValueError(f"{source}: situação de NF desconhecida: {values[unknown].unique().tolist()[:3]}")
        conflicts = values.groupby(keys).nunique()
        if conflicts.gt(1).any():
            raise ValueError(f"{source}: NF repetida com {column} conflitante: {conflicts[conflicts.gt(1)].index.tolist()[:3]}")


def validate_companies(sources: dict[str, pd.DataFrame]) -> None:
    known = {}
    for source, frame in sources.items():
        if "Empresa" not in frame:
            continue
        companies = normalize_status(frame["Empresa"])
        companies = companies[companies.ne("")].unique().tolist()
        if len(companies) > 1:
            raise ValueError(f"{source}: múltiplas empresas {companies}; extraia uma empresa por execução")
        if companies:
            known[source] = companies[0]
    if len(set(known.values())) > 1:
        raise ValueError(f"Empresas incompatíveis entre os extratos: {known}")


def parse_dates(series: pd.Series) -> pd.Series:
    # Datas Excel já são datetime; strings brasileiras são interpretadas dia/mês.
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series, errors="coerce")
    def parse(value):
        if pd.isna(value):
            return pd.NaT
        text = str(value).strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}", text):
            return pd.to_datetime(text, errors="coerce")
        return pd.to_datetime(value, errors="coerce", dayfirst=True)
    return pd.to_datetime(series.map(parse), errors="coerce")


def sap_document_mask(frame: pd.DataFrame) -> pd.Series:
    """Linhas monetárias sem identificação ficam em revisão, fora dos movimentos."""
    identified = pd.Series(False, index=frame.index)
    for column in ("Referência", "Nº documento", "Conta"):
        if column in frame:
            values = normalize_nf(frame[column])
            identified |= values.ne("") & ~values.str.lower().isin({"nan", "none", "0"})
    if "Tipo de documento" in frame:
        identified |= normalize_status(frame["Tipo de documento"]).ne("")
    return identified


def control_inputs(
    sources: dict[str, pd.DataFrame], *, competence: str | None = None,
    date_basis: str | None = None,
) -> pd.DataFrame:
    if competence and (not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", competence) or not date_basis):
        raise ValueError("Informe competência YYYY-MM e critério de data: emissao ou competencia")
    if date_basis and not competence:
        raise ValueError("Critério de data exige --competencia")
    if date_basis and date_basis not in {"emissao", "competencia"}:
        raise ValueError("Critério de data inválido")
    validate_companies(sources)
    rows = []
    period_errors = []
    for source, frame in sources.items():
        key = {"Prefeitura": "Numero NF", "FS10N": "Referência", "ZSD008": "Nº Nota Fiscal"}[source]
        def add(check, result, detail):
            rows.append({"Fonte": source, "Verificação": check, "Resultado": result, "Detalhe": str(detail)})
        add("Linhas", "INFO", len(frame))
        add("Chaves distintas", "INFO", normalize_nf(frame[key]).nunique())
        if "Empresa" in frame:
            companies = normalize_status(frame["Empresa"])
            add("Empresa", "AVISO" if companies.eq("").any() else "INFO",
                f"{companies[companies.ne('')].unique().tolist()}; {int(companies.eq('').sum())} linhas sem empresa")
        else:
            add("Empresa", "AVISO", "Sem identificação de empresa emissora nesta fonte; confirmar escopo da extração")
        duplicates = int(frame.duplicated().sum())
        add("Linhas inteiras repetidas", "AVISO" if duplicates else "OK", f"{duplicates}; preservadas, sem deduplicação automática")
        if source == "FS10N":
            add("Linhas totalmente vazias removidas", "INFO", frame.attrs.get("blank_rows_removed", 0))
            count = int((~valid_nf(frame[key])).sum())
            add("Referências não numéricas ou inválidas", "AVISO" if count else "OK", f"{count}; mantidas para diagnóstico, sem extração automática de NF")
            unidentified = int((~sap_document_mask(frame)).sum())
            add("Linhas SAP sem identificação documental", "AVISO" if unidentified else "OK",
                f"{unidentified}; separadas para revisão, fora dos resumos de movimento por conta")
        if "CNPJ" in frame:
            missing_customer = int(normalize_tax_id(frame["CNPJ"]).eq("").sum())
            add("Documento do tomador ausente", "AVISO" if missing_customer else "OK",
                f"{missing_customer}; comparação cadastral indisponível nessas linhas")
        for basis, column in DATE_COLUMNS[source].items():
            if column not in frame:
                if competence and date_basis == basis:
                    raise ValueError(f"{source}: coluna {column} necessária para validar o período")
                add(column, "AVISO", "Coluna ausente; cobertura de data não validada")
                continue
            dated_frame = frame.loc[sap_document_mask(frame)] if source == "FS10N" else frame
            dates = parse_dates(dated_frame[column])
            invalid = int(dates.isna().sum())
            detail = f"{dates.min()} a {dates.max()}; {invalid} datas inválidas/ausentes"
            add(column, "AVISO" if invalid or not competence else "INFO", detail)
            if competence and date_basis == basis:
                outside = dates.dt.strftime("%Y-%m").ne(competence) | dates.isna()
                if outside.any():
                    period_errors.append(f"{source}/{column}: {int(outside.sum())} linhas fora de {competence} ou com data inválida")
        if not competence:
            add("Período", "AVISO", "Sem competência e critério definidos; confirme os recortes antes do aceite")
        rows.extend(frame.attrs.get("quality_issues", []))
    if period_errors:
        raise ValueError("; ".join(period_errors) + "; nenhum registro foi descartado")
    return pd.DataFrame(rows, columns=["Fonte", "Verificação", "Resultado", "Detalhe"])

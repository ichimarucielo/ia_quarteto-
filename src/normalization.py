"""Conversão explícita de valores, identificadores e status, sem zeros artificiais."""

import logging
import math
import re
from decimal import Decimal
from numbers import Number

import pandas as pd

logger = logging.getLogger(__name__)


def sap_label(value):
    """Apresentação SAP; aceita a nomenclatura antiga nos extratos recebidos."""
    return re.sub(r"billing", "SAP", value, flags=re.IGNORECASE) if isinstance(value, str) else value


def normalize_nf(series: pd.Series) -> pd.Series:
    """Preserva zeros à esquerda; remove apenas decimais zero de números inteiros."""
    return (series.fillna("").astype(str).str.strip()
            .str.replace(r"^(\d+)\.0+$", r"\1", regex=True))


def normalize_status(series: pd.Series) -> pd.Series:
    return series.fillna("").astype(str).str.strip().str.upper()


def cancelled_status(series: pd.Series) -> pd.Series:
    return normalize_status(series).isin({"CANCELADA", "CANCELADO"})


def normalize_tax_id(series: pd.Series) -> pd.Series:
    identifiers = normalize_nf(series).str.upper().str.replace(r"[.\s/\-]", "", regex=True)
    return identifiers.where(identifiers.eq(""), identifiers.str.zfill(14))


def valid_nf(series: pd.Series) -> pd.Series:
    keys = normalize_nf(series)
    return keys.str.fullmatch(r"\d+").fillna(False) & keys.str.contains("[1-9]", regex=True)


def _money(value) -> float:
    if pd.isna(value) or isinstance(value, bool):
        raise ValueError("valor ausente ou inválido")
    if isinstance(value, (Number, Decimal)):
        number = float(value)
    else:
        text = str(value).replace("\u00a0", " ").strip()
        text = re.sub(r"^R\$\s*", "", text).strip()
        if text.startswith("(") and text.endswith(")"):
            text = "-" + text[1:-1].strip()
        if text.endswith("-") and not text.startswith(("+", "-")):
            text = "-" + text[:-1].strip()
        if re.fullmatch(r"[+-]?\d+", text):
            pass
        elif re.fullmatch(r"[+-]?\d{1,3}[.,]\d{3}", text):
            raise ValueError("separador monetário ambíguo")
        elif re.fullmatch(r"[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,6}", text):
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+\.\d{1,6}", text):
            text = text.replace(",", "")
        elif re.fullmatch(r"[+-]?\d+\.\d{1,6}", text):
            pass
        elif re.fullmatch(r"[+-]?\d{1,3}(?:\.\d{3}){2,}", text):
            text = text.replace(".", "")
        else:
            raise ValueError("formato monetário inválido ou ambíguo")
        number = float(Decimal(text))
    if not math.isfinite(number):
        raise ValueError("valor não finito")
    return number


def normalize_money(
    series: pd.Series, source: str, column: str, *, required: bool = True
) -> tuple[pd.Series, list[dict]]:
    converted, invalid = [], []
    for position, value in enumerate(series):
        try:
            converted.append(_money(value))
        except (ValueError, TypeError, OverflowError):
            converted.append(float("nan"))
            invalid.append({"linha": position + 2, "valor": str(value)})
    issues = []
    if invalid:
        detail = f"{source}/{column}: {len(invalid)} valores ausentes, inválidos ou ambíguos; amostra: {invalid[:3]}"
        if required:
            raise ValueError(detail)
        logger.warning(detail)
        issues.append({"Fonte": source, "Verificação": column, "Resultado": "AVISO", "Detalhe": detail})
    return pd.Series(converted, index=series.index, dtype="float64"), issues


def clean_columns(dataframe: pd.DataFrame) -> pd.DataFrame:
    dataframe = dataframe.copy()
    dataframe.columns = [sap_label(str(column).strip()) for column in dataframe.columns]
    return dataframe


def normalize_fs10n(dataframe: pd.DataFrame) -> pd.DataFrame:
    dataframe = clean_columns(dataframe)
    dataframe.drop(columns=[c for c in dataframe if c.lower() == "nan"],
                   inplace=True, errors="ignore")
    dataframe["Montante em moeda interna"], _ = normalize_money(
        dataframe["Montante em moeda interna"], "FS10N", "Montante em moeda interna"
    )
    return dataframe


def normalize_prefeitura(dataframe: pd.DataFrame) -> pd.DataFrame:
    dataframe = clean_columns(dataframe)
    issues = []
    for column in ("Valor Serviço", "Total NF", "Valor Fatura"):
        if column in dataframe:
            dataframe[column], found = normalize_money(
                dataframe[column], "Prefeitura", column, required=column == "Valor Serviço"
            )
            issues.extend(found)
    if "CNPJ" in dataframe:
        dataframe["CNPJ"] = normalize_tax_id(dataframe["CNPJ"])
    for column in ("Numero NF", "Numero RPS", "Numerp RPS", "NF Substituida por",
                   "Chave de acesso da NFS-e"):
        if column in dataframe:
            dataframe[column] = normalize_nf(dataframe[column])
    dataframe.attrs["quality_issues"] = issues
    return dataframe


def normalize_zsd008(dataframe: pd.DataFrame) -> pd.DataFrame:
    dataframe = clean_columns(dataframe)
    dataframe["Valor Bruto"], _ = normalize_money(dataframe["Valor Bruto"], "ZSD008", "Valor Bruto")
    return dataframe

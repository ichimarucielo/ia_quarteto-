"""Cruzamento de existência por NF usado na aba Nao_Conciliadas.

Uma NF presente nas duas fontes fica fora desta aba, mesmo se houver diferença
de valor ou cancelamento. Mudar esses critérios exige uma mudança de regra.
"""

import pandas as pd

from decimal import Decimal, ROUND_HALF_UP

from src.normalization import cancelled_status, normalize_nf, normalize_tax_id, normalize_status
from src.validation import validate_keys


def active_scope(prefeitura, other, key):
    """Recorte fiscal explícito: ativas, canceladas e sem situação confirmada."""
    validate_keys(prefeitura, "Numero NF", "Prefeitura")
    active = prefeitura[normalize_status(prefeitura["Nf Ativa"]).eq("SIM")].copy()
    cancelled = prefeitura[cancelled_status(prefeitura["Nf Ativa"])].copy()
    keys = normalize_nf(other[key])
    active_mask = keys.isin(normalize_nf(active["Numero NF"]))
    cancelled_mask = keys.isin(normalize_nf(cancelled["Numero NF"]))
    return (active, other[active_mask].copy(), other[cancelled_mask].copy(),
            other[~active_mask & ~cancelled_mask].copy())


def find_unmatched(
    prefeitura_df: pd.DataFrame, zsd008_df: pd.DataFrame
) -> pd.DataFrame:
    validate_keys(prefeitura_df, "Numero NF", "Prefeitura")
    validate_keys(zsd008_df, "Nº Nota Fiscal", "ZSD008")
    prefeitura, zsd008 = prefeitura_df.copy(), zsd008_df.copy()
    prefeitura["_nf"] = normalize_nf(prefeitura["Numero NF"])
    zsd008["_nf"] = normalize_nf(zsd008["Nº Nota Fiscal"])
    prefeitura_by_nf = prefeitura.groupby("_nf", as_index=False).agg({
        "Numero NF": "first", "Tomador": "first",
        "Valor Serviço": "sum", "Nf Ativa": "first",
    }).set_index("_nf", drop=False)
    zsd008_by_nf = zsd008.groupby("_nf", as_index=False).agg({
        "Nº Nota Fiscal": "first", "Razão Social": "first", "Valor Bruto": "sum",
    }).set_index("_nf", drop=False)
    prefeitura_keys = set(prefeitura_by_nf["_nf"])
    zsd008_keys = set(zsd008_by_nf["_nf"])
    rows = []
    for nf in sorted(prefeitura_keys - zsd008_keys):
        row = prefeitura_by_nf.loc[nf]
        rows.append({
            "Status Conciliação": "Não Conciliada",
            "Tipo Exceção": "PREFEITURA_SEM_SAP",
            "NF Prefeitura": row["Numero NF"], "NF SAP": "",
            "Cliente Prefeitura": row["Tomador"], "Cliente SAP": "",
            "Valor Prefeitura": row["Valor Serviço"], "Valor SAP": 0,
            "Diferença": row["Valor Serviço"],
            "Motivo": "NF emitida na Prefeitura sem correspondência no SAP",
            "Status NF Prefeitura": row["Nf Ativa"],
        })
    for nf in sorted(zsd008_keys - prefeitura_keys):
        row = zsd008_by_nf.loc[nf]
        rows.append({
            "Status Conciliação": "Não Conciliada",
            "Tipo Exceção": "SAP_SEM_PREFEITURA",
            "NF Prefeitura": "", "NF SAP": row["Nº Nota Fiscal"],
            "Cliente Prefeitura": "", "Cliente SAP": row["Razão Social"],
            "Valor Prefeitura": 0, "Valor SAP": row["Valor Bruto"],
            "Diferença": -row["Valor Bruto"],
            "Motivo": "NF existente no SAP sem correspondência na Prefeitura",
            "Status NF Prefeitura": "",
        })
    return pd.DataFrame(rows, columns=[
        "Status Conciliação", "Tipo Exceção", "NF Prefeitura", "NF SAP",
        "Cliente Prefeitura", "Cliente SAP", "Valor Prefeitura", "Valor SAP",
        "Diferença", "Motivo", "Status NF Prefeitura",
    ])


def compare_values(
    prefeitura_df: pd.DataFrame, other_df: pd.DataFrame, *,
    other_key: str, other_value: str, absolute_other: bool = False,
    tolerance: float = 0.01,
) -> pd.DataFrame:
    """Diagnóstico de valor das NFs comuns; agrega antes de comparar."""
    left = prefeitura_df.assign(_nf=normalize_nf(prefeitura_df["Numero NF"]))
    right = other_df.assign(_nf=normalize_nf(other_df[other_key]))
    left_values = left.groupby("_nf")["Valor Serviço"].sum()
    right_values = right.groupby("_nf")[other_value].sum()
    if absolute_other:
        right_values = right_values.abs()
    common = left_values.index.intersection(right_values.index).sort_values()
    result = pd.DataFrame({
        "NF": common,
        "Valor Prefeitura": left_values.reindex(common).to_numpy(),
        "Valor Comparado": right_values.reindex(common).to_numpy(),
    })
    result["Diferença"] = [float((Decimal(str(a)) - Decimal(str(b))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )) for a, b in zip(result["Valor Prefeitura"], result["Valor Comparado"])]
    return result[result["Diferença"].abs().gt(tolerance)].reset_index(drop=True)


def cancelled_in_zsd008(
    prefeitura_df: pd.DataFrame, zsd008_df: pd.DataFrame
) -> pd.DataFrame:
    cancelled = prefeitura_df[
        cancelled_status(prefeitura_df["Nf Ativa"])
    ].copy()
    zsd008_values = zsd008_df.groupby(normalize_nf(zsd008_df["Nº Nota Fiscal"]))["Valor Bruto"].sum()
    keys = normalize_nf(cancelled["Numero NF"])
    cancelled = cancelled[keys.isin(zsd008_values.index)].copy()
    cancelled["Valor SAP"] = normalize_nf(cancelled["Numero NF"]).map(zsd008_values)
    cancelled["Motivo"] = "NF cancelada na Prefeitura e presente no SAP; verificar tratamento fiscal"
    return cancelled


def compare_customers(prefeitura_df: pd.DataFrame, zsd008_df: pd.DataFrame) -> pd.DataFrame:
    columns = ["NF", "CNPJ Prefeitura", "CNPJ SAP", "Motivo"]
    if "CNPJ" not in prefeitura_df or "CNPJ" not in zsd008_df:
        return pd.DataFrame(columns=columns)
    left = normalize_tax_id(prefeitura_df["CNPJ"]).replace("", pd.NA).groupby(
        normalize_nf(prefeitura_df["Numero NF"])
    ).first()
    right = normalize_tax_id(zsd008_df["CNPJ"]).replace("", pd.NA).groupby(
        normalize_nf(zsd008_df["Nº Nota Fiscal"])
    ).first()
    common = left.index.intersection(right.index).sort_values()
    records = [{"NF": key, "CNPJ Prefeitura": left[key], "CNPJ SAP": right[key],
                "Motivo": "Mesmo número de NF com documento do tomador diferente; investigar identidade"}
               for key in common if pd.notna(left[key]) and pd.notna(right[key]) and left[key] != right[key]]
    return pd.DataFrame(records, columns=columns)

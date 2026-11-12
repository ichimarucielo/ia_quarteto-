"""Cruzamento de existência por NF usado na aba Nao_Conciliadas.

Uma NF presente nas duas fontes fica fora desta aba, mesmo se houver diferença
de valor ou cancelamento. Mudar esses critérios exige uma mudança de regra.
"""

import pandas as pd

from decimal import Decimal, ROUND_HALF_UP

from src.normalization import cancelled_status, normalize_nf, normalize_tax_id
from src.validation import validate_keys


def find_unmatched(
    prefeitura_df: pd.DataFrame, billing_df: pd.DataFrame
) -> pd.DataFrame:
    validate_keys(prefeitura_df, "Numero NF", "Prefeitura")
    validate_keys(billing_df, "Nº Nota Fiscal", "ZSD008")
    prefeitura, billing = prefeitura_df.copy(), billing_df.copy()
    prefeitura["_nf"] = normalize_nf(prefeitura["Numero NF"])
    billing["_nf"] = normalize_nf(billing["Nº Nota Fiscal"])
    prefeitura_by_nf = prefeitura.groupby("_nf", as_index=False).agg({
        "Numero NF": "first", "Tomador": "first",
        "Valor Serviço": "sum", "Nf Ativa": "first",
    }).set_index("_nf", drop=False)
    billing_by_nf = billing.groupby("_nf", as_index=False).agg({
        "Nº Nota Fiscal": "first", "Razão Social": "first", "Valor Bruto": "sum",
    }).set_index("_nf", drop=False)
    prefeitura_keys = set(prefeitura_by_nf["_nf"])
    billing_keys = set(billing_by_nf["_nf"])
    rows = []
    for nf in sorted(prefeitura_keys - billing_keys):
        row = prefeitura_by_nf.loc[nf]
        rows.append({
            "Status Conciliação": "Não Conciliada",
            "Tipo Exceção": "PREFEITURA_SEM_BILLING",
            "NF Prefeitura": row["Numero NF"], "NF Billing": "",
            "Cliente Prefeitura": row["Tomador"], "Cliente Billing": "",
            "Valor Prefeitura": row["Valor Serviço"], "Valor Billing": 0,
            "Diferença": row["Valor Serviço"],
            "Motivo": "NF emitida na Prefeitura sem correspondência no Billing",
            "Status NF Prefeitura": row["Nf Ativa"],
        })
    for nf in sorted(billing_keys - prefeitura_keys):
        row = billing_by_nf.loc[nf]
        rows.append({
            "Status Conciliação": "Não Conciliada",
            "Tipo Exceção": "BILLING_SEM_PREFEITURA",
            "NF Prefeitura": "", "NF Billing": row["Nº Nota Fiscal"],
            "Cliente Prefeitura": "", "Cliente Billing": row["Razão Social"],
            "Valor Prefeitura": 0, "Valor Billing": row["Valor Bruto"],
            "Diferença": -row["Valor Bruto"],
            "Motivo": "NF existente no Billing sem correspondência na Prefeitura",
            "Status NF Prefeitura": "",
        })
    return pd.DataFrame(rows, columns=[
        "Status Conciliação", "Tipo Exceção", "NF Prefeitura", "NF Billing",
        "Cliente Prefeitura", "Cliente Billing", "Valor Prefeitura", "Valor Billing",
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


def cancelled_in_billing(
    prefeitura_df: pd.DataFrame, billing_df: pd.DataFrame
) -> pd.DataFrame:
    cancelled = prefeitura_df[
        cancelled_status(prefeitura_df["Nf Ativa"])
    ].copy()
    billing_values = billing_df.groupby(normalize_nf(billing_df["Nº Nota Fiscal"]))["Valor Bruto"].sum()
    keys = normalize_nf(cancelled["Numero NF"])
    cancelled = cancelled[keys.isin(billing_values.index)].copy()
    cancelled["Valor Billing"] = normalize_nf(cancelled["Numero NF"]).map(billing_values)
    cancelled["Motivo"] = "NF cancelada na Prefeitura e presente no Billing; verificar tratamento fiscal"
    return cancelled


def compare_customers(prefeitura_df: pd.DataFrame, billing_df: pd.DataFrame) -> pd.DataFrame:
    columns = ["NF", "CNPJ Prefeitura", "CNPJ Billing", "Motivo"]
    if "CNPJ" not in prefeitura_df or "CNPJ" not in billing_df:
        return pd.DataFrame(columns=columns)
    left = normalize_tax_id(prefeitura_df["CNPJ"]).replace("", pd.NA).groupby(
        normalize_nf(prefeitura_df["Numero NF"])
    ).first()
    right = normalize_tax_id(billing_df["CNPJ"]).replace("", pd.NA).groupby(
        normalize_nf(billing_df["Nº Nota Fiscal"])
    ).first()
    common = left.index.intersection(right.index).sort_values()
    records = [{"NF": key, "CNPJ Prefeitura": left[key], "CNPJ Billing": right[key],
                "Motivo": "Mesmo número de NF com documento do tomador diferente; investigar identidade"}
               for key in common if pd.notna(left[key]) and pd.notna(right[key]) and left[key] != right[key]]
    return pd.DataFrame(records, columns=columns)

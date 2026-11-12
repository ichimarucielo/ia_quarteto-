"""Abas do Report: Billing completo, resumo e ausências por NF."""

import pandas as pd

from src.normalization import normalize_nf
from src.reconciliation import cancelled_in_billing, compare_customers, compare_values, find_unmatched
from src.validation import BILLING_COLUMNS


def build_report(
    prefeitura_df: pd.DataFrame, zsd008_df: pd.DataFrame
) -> dict[str, pd.DataFrame]:
    billing = zsd008_df[BILLING_COLUMNS].copy()
    billing.sort_values(by=["Nº Nota Fiscal", "Descrição"], inplace=True)
    billing.reset_index(drop=True, inplace=True)
    setup = billing[
        billing["Descrição"].astype(str).str.contains("SETUP", case=False, na=False)
    ].copy()
    contracts = billing[
        billing["Razão Social"].astype(str).str.contains("CIELO", case=False, na=False)
    ].copy()
    prefeitura_balance = prefeitura_df["Valor Serviço"].sum()
    billing_balance = billing["Valor Bruto"].sum()
    unmatched = find_unmatched(prefeitura_df, billing)
    divergences = compare_values(prefeitura_df, billing, other_key="Nº Nota Fiscal", other_value="Valor Bruto")
    cancellations = cancelled_in_billing(prefeitura_df, billing)
    customers = compare_customers(prefeitura_df, billing)
    only_prefeitura = unmatched["Tipo Exceção"].eq("PREFEITURA_SEM_BILLING")
    only_billing = unmatched["Tipo Exceção"].eq("BILLING_SEM_PREFEITURA")
    common = set(normalize_nf(prefeitura_df["Numero NF"])) & set(normalize_nf(billing["Nº Nota Fiscal"]))
    summary = pd.DataFrame({
        "Indicador": [
            "Saldo Prefeitura", "Saldo Billing", "Diferença",
            "Qtd NFs Prefeitura", "Qtd NFs Billing",
            "Qtd NFs Comuns", "Qtd Somente Prefeitura", "Qtd Somente Billing",
            "Qtd Não Conciliadas", "Qtd NFs Divergência Valor", "Qtd Canceladas no Billing",
            "Qtd NFs Cadastro Divergente",
        ],
        "Valor": [
            prefeitura_balance, billing_balance, prefeitura_balance - billing_balance,
            normalize_nf(prefeitura_df["Numero NF"]).nunique(), normalize_nf(billing["Nº Nota Fiscal"]).nunique(),
            len(common), int(only_prefeitura.sum()), int(only_billing.sum()),
            len(unmatched), len(divergences), normalize_nf(cancellations["Numero NF"]).nunique(),
            len(customers),
        ],
    })
    return {
        "SAP x Prefeitura": summary,
        "Notas Emitidas": billing.copy(),
        "Nao_Conciliadas": unmatched,
        "Setup": setup,
        "Contratos Cielo": contracts,
        "Divergencias_Valor": divergences,
        "Canceladas_Billing": cancellations,
        "Cadastro_Divergente": customers,
    }

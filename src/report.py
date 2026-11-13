"""Abas do Report: SAP completo, resumo e ausências por NF."""

import pandas as pd

from src.normalization import normalize_nf
from src.reconciliation import cancelled_in_zsd008, compare_customers, compare_values, find_unmatched
from src.validation import SAP_COLUMNS


def build_report(
    prefeitura_df: pd.DataFrame, zsd008_df: pd.DataFrame
) -> dict[str, pd.DataFrame]:
    zsd008 = zsd008_df[SAP_COLUMNS].copy()
    zsd008.sort_values(by=["Nº Nota Fiscal", "Descrição"], inplace=True)
    zsd008.reset_index(drop=True, inplace=True)
    setup = zsd008[
        zsd008["Descrição"].astype(str).str.contains("SETUP", case=False, na=False)
    ].copy()
    contracts = zsd008[
        zsd008["Razão Social"].astype(str).str.contains("CIELO", case=False, na=False)
    ].copy()
    prefeitura_balance = prefeitura_df["Valor Serviço"].sum()
    zsd008_balance = zsd008["Valor Bruto"].sum()
    unmatched = find_unmatched(prefeitura_df, zsd008)
    divergences = compare_values(prefeitura_df, zsd008, other_key="Nº Nota Fiscal", other_value="Valor Bruto")
    cancellations = cancelled_in_zsd008(prefeitura_df, zsd008)
    customers = compare_customers(prefeitura_df, zsd008)
    only_prefeitura = unmatched["Tipo Exceção"].eq("PREFEITURA_SEM_SAP")
    only_zsd008 = unmatched["Tipo Exceção"].eq("SAP_SEM_PREFEITURA")
    common = set(normalize_nf(prefeitura_df["Numero NF"])) & set(normalize_nf(zsd008["Nº Nota Fiscal"]))
    summary = pd.DataFrame({
        "Indicador": [
            "Saldo Prefeitura", "Saldo SAP", "Diferença",
            "Qtd NFs Prefeitura", "Qtd NFs SAP",
            "Qtd NFs Comuns", "Qtd Somente Prefeitura", "Qtd Somente SAP",
            "Qtd Não Conciliadas", "Qtd NFs Divergência Valor", "Qtd Canceladas no SAP",
            "Qtd NFs Cadastro Divergente",
        ],
        "Valor": [
            prefeitura_balance, zsd008_balance, prefeitura_balance - zsd008_balance,
            normalize_nf(prefeitura_df["Numero NF"]).nunique(), normalize_nf(zsd008["Nº Nota Fiscal"]).nunique(),
            len(common), int(only_prefeitura.sum()), int(only_zsd008.sum()),
            len(unmatched), len(divergences), normalize_nf(cancellations["Numero NF"]).nunique(),
            len(customers),
        ],
    })
    return {
        "SAP x Prefeitura": summary,
        "Notas Emitidas": zsd008.copy(),
        "Nao_Conciliadas": unmatched,
        "Setup": setup,
        "Contratos Cielo": contracts,
        "Divergencias_Valor": divergences,
        "Canceladas_SAP": cancellations,
        "Cadastro_Divergente": customers,
    }

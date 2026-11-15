"""Abas do Report: SAP completo, resumo e ausências por NF."""

import pandas as pd

from src.normalization import normalize_nf
from src.reconciliation import active_scope, cancelled_in_zsd008, compare_customers, compare_values, find_unmatched
from src.validation import SAP_COLUMNS, validate_keys


def build_report(
    prefeitura_df: pd.DataFrame, zsd008_df: pd.DataFrame
) -> dict[str, pd.DataFrame]:
    zsd008 = zsd008_df[SAP_COLUMNS].copy()
    zsd008.sort_values(by=["Nº Nota Fiscal", "Descrição"], inplace=True)
    zsd008.reset_index(drop=True, inplace=True)
    validate_keys(zsd008, "Nº Nota Fiscal", "ZSD008")
    complete = zsd008.copy()
    active, zsd008, cancelled_rows, unknown = active_scope(prefeitura_df, complete, "Nº Nota Fiscal")
    setup = zsd008[
        zsd008["Descrição"].astype(str).str.contains("SETUP", case=False, na=False)
    ].copy()
    contracts = zsd008[
        zsd008["Razão Social"].astype(str).str.contains("CIELO", case=False, na=False)
    ].copy()
    prefeitura_balance = active["Valor Serviço"].sum()
    zsd008_balance = zsd008["Valor Bruto"].sum()
    unmatched = find_unmatched(active, zsd008)
    divergences = compare_values(active, zsd008, other_key="Nº Nota Fiscal", other_value="Valor Bruto")
    cancellations = cancelled_in_zsd008(prefeitura_df, complete)
    customers = compare_customers(active, zsd008)
    only_prefeitura = unmatched["Tipo Exceção"].eq("PREFEITURA_SEM_SAP")
    only_zsd008 = unmatched["Tipo Exceção"].eq("SAP_SEM_PREFEITURA")
    common = set(normalize_nf(active["Numero NF"])) & set(normalize_nf(zsd008["Nº Nota Fiscal"]))
    summary = pd.DataFrame({
        "Indicador": [
            "Saldo Prefeitura", "Saldo SAP", "Diferença",
            "Qtd NFs Prefeitura", "Qtd NFs SAP",
            "Qtd NFs Comuns", "Qtd Somente Prefeitura", "Qtd Somente SAP",
            "Qtd Não Conciliadas", "Qtd NFs Divergência Valor",
            "Qtd NFs Cadastro Divergente",
        ],
        "Valor": [
            prefeitura_balance, zsd008_balance, prefeitura_balance - zsd008_balance,
            normalize_nf(active["Numero NF"]).nunique(), normalize_nf(zsd008["Nº Nota Fiscal"]).nunique(),
            len(common), int(only_prefeitura.sum()), int(only_zsd008.sum()),
            len(unmatched), len(divergences),
            len(customers),
        ],
    })
    return {
        "SAP x Prefeitura": summary,
        "Notas Emitidas": zsd008.copy(),
        "ZSD008 Completo": complete,
        "ZSD008 Canceladas": cancelled_rows,
        "SAP_Sem_Prefeitura": unknown,
        "Nao_Conciliadas": unmatched,
        "Setup": setup,
        "Contratos Cielo": contracts,
        "Divergencias_Valor": divergences,
        "Canceladas_SAP": cancellations,
        "Cadastro_Divergente": customers,
    }

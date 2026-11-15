"""Abas do Check: Prefeitura ativa e documentos RV por referência exata."""

import pandas as pd

from src.normalization import cancelled_status, normalize_nf, normalize_status, valid_nf
from src.reconciliation import compare_values
from src.validation import validate_keys


def build_check(
    prefeitura_df: pd.DataFrame, fs10n_df: pd.DataFrame
) -> dict[str, pd.DataFrame]:
    validate_keys(prefeitura_df, "Numero NF", "Prefeitura")
    active = prefeitura_df[
        normalize_status(prefeitura_df["Nf Ativa"]).eq("SIM")
    ].copy()
    cancelled = prefeitura_df[
        cancelled_status(prefeitura_df["Nf Ativa"])
    ].copy()
    prefeitura_nfs = set(normalize_nf(active["Numero NF"]))
    references = normalize_nf(fs10n_df["Referência"])
    document_types = normalize_status(fs10n_df["Tipo de documento"])
    issued = fs10n_df[
        document_types.eq("RV") & references.isin(prefeitura_nfs)
    ].copy()
    reversed_documents = fs10n_df[document_types.eq("EF")].copy()
    cancellations = fs10n_df[document_types.isin(["EF", "DG"])].copy()
    sap_references = set(normalize_nf(issued["Referência"]))
    exceptions = active[
        normalize_nf(active["Numero NF"]).isin(prefeitura_nfs - sap_references)
    ].copy()
    exceptions["Status Conciliação"] = "Não Conciliada"
    exceptions["Motivo"] = "Pendente Classificação"
    prefeitura_balance = active["Valor Serviço"].sum()
    # Absoluto da soma dos RV encontrados; não é a soma dos absolutos da FS10N.
    sap_balance = abs(issued["Montante em moeda interna"].astype(float).sum())
    divergences = compare_values(active, issued, other_key="Referência",
                                other_value="Montante em moeda interna", absolute_other=True)
    cancelled_nfs = set(normalize_nf(cancelled["Numero NF"]))
    sap_only = fs10n_df[document_types.eq("RV") & ~references.isin(prefeitura_nfs | cancelled_nfs)].copy()
    cancelled_rv = fs10n_df[document_types.eq("RV") & references.isin(cancelled_nfs)].copy()
    sap_only["Motivo"] = "RV sem referência exata na Prefeitura ativa; verificar recorte, status ou referência composta"
    invalid = ~valid_nf(sap_only["Referência"])
    sap_only.loc[invalid, "Motivo"] = "Referência ausente, zero ou composta; sem associação automática de NF"
    summary = pd.DataFrame({
        "Indicador": [
            "Saldo Prefeitura", "Saldo SAP", "Diferença", "Qtd Exceções", "Valor Exceções",
            "Qtd Linhas Exceções", "Qtd NFs Divergência Valor", "Qtd RV sem Prefeitura ativa",
        ],
        "Valor": [
            prefeitura_balance, sap_balance, prefeitura_balance - sap_balance,
            normalize_nf(exceptions["Numero NF"]).nunique(), exceptions["Valor Serviço"].sum(),
            len(exceptions), len(divergences), len(sap_only),
        ],
    })
    return {
        "SAP x Prefeitura": summary,
        "Prefeitura Emitidas": active,
        "Notas Emitidas Razao": issued,
        "Estornadas Razao": reversed_documents,
        "Prefeitura Canceladas": cancelled,
        "Cancelamentos": cancellations,
        "Excecoes": exceptions,
        "Divergencias_Valor": divergences,
        "RV_Sem_Prefeitura_Ativa": sap_only,
        "RV_Canceladas": cancelled_rv,
    }

"""Visão por NF das três fontes; alertas reutilizam os critérios dos relatórios."""
import pandas as pd

from src.normalization import normalize_nf, normalize_status, valid_nf
from src.reconciliation import active_scope

OUTPUT = "Painel_Geral_Faturamento.xlsx"


def build_overview(sources, workbooks):
    pref, sap, zsd008 = (sources[name].copy() for name in ("Prefeitura", "FS10N", "ZSD008"))
    check, report = (workbooks[name] for name in ("Check_Faturamento.xlsx", "Report_Faturamento.xlsx"))
    full_pref, full_sap = pref.copy(), sap.copy()
    pref, zsd008, cancelled_zsd008, unknown_zsd008 = active_scope(pref, zsd008, "Nº Nota Fiscal")
    _, sap, cancelled_sap, unknown_sap = active_scope(full_pref, sap, "Referência")
    pref["NF"] = normalize_nf(pref["Numero NF"])
    pref["Nf Ativa"] = normalize_status(pref["Nf Ativa"])
    zsd008["NF"] = normalize_nf(zsd008["Nº Nota Fiscal"])
    sap["NF"] = normalize_nf(sap["Referência"])
    rv = sap[normalize_status(sap["Tipo de documento"]).eq("RV")]
    valid_rv = rv[valid_nf(rv["NF"])]
    values = [frame.groupby("NF")[column].sum() for frame, column in (
        (pref, "Valor Serviço"), (zsd008, "Valor Bruto"), (valid_rv, "Montante em moeda interna"))]
    keys = sorted(set().union(*(set(series.index) for series in values)))
    detail = pd.DataFrame(index=pd.Index(keys, name="NF"))
    for name, series in zip(("Valor Prefeitura", "Valor SAP", "Movimento SAP RV"), values):
        detail[name] = series.reindex(detail.index)
    detail["Situação Prefeitura"] = pref.groupby("NF")["Nf Ativa"].agg(lambda x: " / ".join(sorted(set(x))))
    detail["Dif. Prefeitura - SAP"] = detail["Valor Prefeitura"] - detail["Valor SAP"]
    detail["Dif. Prefeitura - |SAP RV|"] = detail["Valor Prefeitura"] - detail["Movimento SAP RV"].abs()
    def nf_set(frame, columns):
        return set().union(*(set(normalize_nf(frame[c])) - {""} for c in columns))
    categories = {
        "Ausência Prefeitura × SAP": nf_set(report["Nao_Conciliadas"], ["NF Prefeitura", "NF SAP"]),
        "Ativa sem RV no Check": nf_set(check["Excecoes"], ["Numero NF"]),
        "Valor divergente no Report": nf_set(report["Divergencias_Valor"], ["NF"]),
        "Valor divergente no Check": nf_set(check["Divergencias_Valor"], ["NF"]),
        "Cadastro divergente": nf_set(report["Cadastro_Divergente"], ["NF"]),
    }
    active_keys = set(pref["NF"])
    categories = {label: matched & active_keys for label, matched in categories.items()}
    for label, matched in categories.items():
        detail[label] = detail.index.isin(matched)
    detail["Motivos"] = ["; ".join(label for label, matched in categories.items() if key in matched)
                         for key in detail.index]
    detail["Com alerta"] = detail["Motivos"].ne("")
    detail["Maior valor nominal"] = detail[["Valor Prefeitura", "Valor SAP", "Movimento SAP RV"]].abs().max(axis=1)
    # Presença explícita: ausência permanece nula nos valores e diferenças.
    for label, series in zip(("Presente Prefeitura", "Presente SAP", "Presente SAP RV"), values):
        detail[label] = detail.index.isin(series.index)
    detail = detail.reset_index()
    diagnosis = pd.DataFrame([(label, len(matched)) for label, matched in categories.items()],
                             columns=["Diagnóstico", "NFs únicas na categoria"])
    diagnosis["Rótulo gráfico"] = ["Ausências", "Ativas sem RV", "Valor Report", "Valor Check", "Cadastro"]
    check_summary = check["SAP x Prefeitura"].set_index("Indicador")["Valor"]
    active_total = float(pref.loc[normalize_status(pref["Nf Ativa"]).eq("SIM"), "Valor Serviço"].sum())
    metrics = pd.DataFrame([
        ("SAP — valor bruto", float(zsd008["Valor Bruto"].sum())),
        ("Prefeitura — NFs ativas", active_total),
        ("SAP — RV do Check (absoluto da soma)", float(check_summary["Saldo SAP"])),
        ("NFs únicas com alerta", int(detail["Com alerta"].sum())),
        ("Diferença Prefeitura ativa - SAP", float(pref["Valor Serviço"].sum() - zsd008["Valor Bruto"].sum())),
        ("Diferença Prefeitura ativa - SAP Check", float(check_summary["Diferença"])),
        ("NFs únicas nas três fontes", len(detail)),
        ("RV sem referência válida (linhas)", int((~valid_nf(rv["NF"])).sum())),
        ("Prefeitura — NFs ativas (total)", float(pref["Valor Serviço"].sum())),
    ], columns=["Indicador", "Valor"])
    account_key = full_sap["Conta"].fillna("Conta não informada").astype(str) if "Conta" in full_sap else pd.Series("Conta não informada", index=full_sap.index)
    accounts = full_sap.assign(Conta=account_key).groupby("Conta", as_index=False).agg(
        Movimento=("Montante em moeda interna", "sum"), Linhas=("Referência", "size"))
    priorities = detail[detail["Com alerta"]].sort_values(["Maior valor nominal", "NF"], ascending=[False, True])
    return {"Métricas": metrics, "Diagnósticos": diagnosis, "Conciliação por NF": detail,
            "Movimento por conta": accounts,
            "RV sem referência": unknown_sap[normalize_status(unknown_sap["Tipo de documento"]).eq("RV") & ~valid_nf(unknown_sap["Referência"])].copy(),
            "Prefeitura Canceladas": full_pref[~normalize_status(full_pref["Nf Ativa"]).eq("SIM")].copy(),
            "FS10N Canceladas": cancelled_sap, "ZSD008 Canceladas": cancelled_zsd008,
            "FS10N Sem Prefeitura": unknown_sap, "ZSD008 Sem Prefeitura": unknown_zsd008,
            "Prioridades": priorities, "Controle das fontes": check["Controle_Entradas"].copy()}

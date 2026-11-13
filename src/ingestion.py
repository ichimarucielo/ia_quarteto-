"""Leitura com validação de layout e preservação dos identificadores."""

import logging
from pathlib import Path

import pandas as pd

from src.normalization import clean_columns
from src.validation import REQUIRED_COLUMNS, validate_layout

logger = logging.getLogger(__name__)


def read_prefeitura(file_path: Path) -> pd.DataFrame:
    identifiers = {column: str for column in (
        "CNPJ", "Numero NF", "Numero RPS", "Numerp RPS", "NF Substituida por",
        "Chave de acesso da NFS-e", "Código de Autenticidade",
    )}
    last_error = None
    for encoding in ("utf-8-sig", "cp1252", "latin1"):
        try:
            header = pd.read_csv(file_path, sep=";", encoding=encoding, nrows=0).columns
            types = {column: str for column in header if str(column).strip() in identifiers}
            dataframe = clean_columns(pd.read_csv(
                file_path, sep=";", encoding=encoding, dtype=types, low_memory=False,
            ))
            validate_layout(dataframe, "Prefeitura")
            logger.info("Prefeitura: %s linhas (%s)", len(dataframe), encoding)
            return dataframe
        except UnicodeDecodeError as error:
            last_error = error
    raise ValueError(f"Não foi possível ler Prefeitura: {file_path}") from last_error


def read_fs10n(file_path: Path) -> pd.DataFrame:
    raw = pd.read_excel(file_path, header=None, engine="openpyxl")
    required = REQUIRED_COLUMNS["FS10N"]
    header = next((position for position in range(min(20, len(raw)))
                   if required.issubset({str(value).strip() for value in raw.iloc[position]})), None)
    if header is None:
        raise ValueError("FS10N: cabeçalho obrigatório não encontrado nas primeiras 20 linhas")
    dataframe = raw.iloc[header + 1:].copy()
    dataframe.columns = [str(value).strip() for value in raw.iloc[header]]
    blank_count = int(dataframe.isna().all(axis=1).sum())
    dataframe = dataframe.dropna(how="all")
    source_rows = (dataframe.index + 1).tolist()
    dataframe.reset_index(drop=True, inplace=True)
    dataframe.attrs["source_rows"] = source_rows
    dataframe.attrs["blank_rows_removed"] = blank_count
    validate_layout(dataframe, "FS10N")
    logger.info("FS10N: %s linhas; cabeçalho na linha %s", len(dataframe), header + 1)
    return dataframe


def read_zsd008(file_path: Path) -> pd.DataFrame:
    identifiers = {"Nº Nota Fiscal", "N° RPS", "CNPJ"}
    header = pd.read_excel(file_path, engine="openpyxl", nrows=0).columns
    types = {column: str for column in header if str(column).strip() in identifiers}
    dataframe = clean_columns(pd.read_excel(file_path, engine="openpyxl",
                                           dtype=types))
    validate_layout(dataframe, "ZSD008")
    logger.info("ZSD008: %s linhas", len(dataframe))
    return dataframe

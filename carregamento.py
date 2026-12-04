"""Leitura das planilhas dos fornecedores e padronização para um formato único."""

import io

import numpy as np
import pandas as pd

COLUNAS_OFICIAIS = [
    "Fornecedor", "Operação", "Frota", "Evento",
    "Hora_alarme", "Hora_chegada_alarme", "Latitude", "Longitude",
]
COLUNAS_TEXTO = ["Operação", "Frota", "Evento"]
NAO_INFORMADO = "Não informado"

# Cada fornecedor é reconhecido por uma coluna que só ele tem ("assinatura").
# As chaves de "renomear" são comparadas sem diferenciar maiúsculas/minúsculas.
# Para incluir um fornecedor novo, basta adicionar uma entrada aqui.
FORNECEDORES = [
    {
        "nome": "FT-CLOUD",
        "assinatura": "hora de completação de evidências",
        "renomear": {
            "frota": "Operação",
            "número de registro do veículo": "Frota",
            "tipo de alarme": "Evento",
            "tempo de alarme": "Hora_alarme",
            "hora de completação de evidências": "Hora_chegada_alarme",
        },
    },
    {
        "nome": "HAT-CLOUD",
        "assinatura": "received time",
        "renomear": {
            "organization": "Operação",
            "plate no.": "Frota",
            "alarm item": "Evento",
            "alarm time": "Hora_alarme",
            "received time": "Hora_chegada_alarme",
        },
    },
    {
        "nome": "PARGUS",
        "assinatura": "hora_chegada_alarme",
        "renomear": {
            "operacao": "Operação",
            "operação": "Operação",
            "frota": "Frota",
            "evento": "Evento",
            "hora_alarme": "Hora_alarme",
            "hora_chegada_alarme": "Hora_chegada_alarme",
        },
    },
]

# Nomes aceitos para as coordenadas, em qualquer fornecedor.
NOMES_LATITUDE = {"latitude", "lat", "lat.", "纬度"}
NOMES_LONGITUDE = {"longitude", "lon", "long", "lng", "lon.", "long.", "经度"}
# Colunas com as duas coordenadas juntas, por exemplo "-23.55, -46.63".
NOMES_LOCALIZACAO = {"localização", "localizacao", "location", "posição", "posicao",
                     "position", "coordenadas", "coordinates", "gps"}


def ler_arquivo(nome: str, conteudo: bytes) -> pd.DataFrame:
    """Lê CSV (separador e codificação detectados) ou Excel a partir dos bytes."""
    if nome.lower().endswith(".csv"):
        for encoding in ("utf-8-sig", "latin-1"):
            try:
                return pd.read_csv(io.BytesIO(conteudo), sep=None, engine="python", encoding=encoding)
            except UnicodeDecodeError:
                continue
    return pd.read_excel(io.BytesIO(conteudo))


def _identificar_fornecedor(colunas_lower: set[str]) -> dict | None:
    for forn in FORNECEDORES:
        if forn["assinatura"] in colunas_lower:
            return forn
    return None


def _separar_localizacao(serie: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Extrai latitude e longitude de uma coluna de texto com os dois números."""
    numeros = serie.astype(str).str.findall(r"-?\d+(?:[.,]\d+)?")
    lat = numeros.str[0].str.replace(",", ".", regex=False)
    lon = numeros.str[1].str.replace(",", ".", regex=False)
    return lat, lon


def padronizar(df: pd.DataFrame) -> tuple[pd.DataFrame | None, str | None]:
    """Converte a planilha de um fornecedor para COLUNAS_OFICIAIS.

    Devolve (None, None) quando o formato não é reconhecido.
    """
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    lower = {c: c.lower() for c in df.columns}

    forn = _identificar_fornecedor(set(lower.values()))
    if forn is None:
        return None, None

    renomear = {}
    for col, col_lower in lower.items():
        if col_lower in forn["renomear"]:
            renomear[col] = forn["renomear"][col_lower]
        elif col_lower in NOMES_LATITUDE:
            renomear[col] = "Latitude"
        elif col_lower in NOMES_LONGITUDE:
            renomear[col] = "Longitude"
    df = df.rename(columns=renomear)
    # Se o arquivo tiver duas colunas com o mesmo nome final, fica a primeira.
    df = df.loc[:, ~df.columns.duplicated()]

    if "Latitude" not in df.columns or "Longitude" not in df.columns:
        col_loc = next((c for c in df.columns if c.lower() in NOMES_LOCALIZACAO), None)
        if col_loc is not None:
            df["Latitude"], df["Longitude"] = _separar_localizacao(df[col_loc])

    df["Fornecedor"] = forn["nome"]
    for col in COLUNAS_OFICIAIS:
        if col not in df.columns:
            df[col] = np.nan

    df = df[COLUNAS_OFICIAIS]
    for col in COLUNAS_TEXTO:
        texto = df[col].astype("string").str.strip()
        df[col] = texto.mask(texto.isna() | (texto == "") | (texto.str.lower() == "nan"), NAO_INFORMADO).astype(object)
    return df, forn["nome"]


def _converter_data(serie: pd.Series) -> pd.Series:
    """Converte datas; aceita textos dd/mm/aaaa, ISO e datas já lidas pelo Excel."""
    if pd.api.types.is_datetime64_any_dtype(serie):
        return serie.dt.tz_localize(None) if serie.dt.tz is not None else serie
    texto = serie.astype("string").str.strip()
    iso = texto.str.match(r"^\d{4}-\d{2}-\d{2}", na=False)
    resultado = pd.Series(pd.NaT, index=serie.index, dtype="datetime64[ns]")
    if iso.any():
        resultado[iso] = pd.to_datetime(texto[iso], errors="coerce", format="ISO8601", utc=True).dt.tz_localize(None)
    if (~iso).any():
        resultado[~iso] = pd.to_datetime(texto[~iso], errors="coerce", dayfirst=True, format="mixed")
    return resultado


def converter_datas(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for col in ("Hora_alarme", "Hora_chegada_alarme"):
        df[col] = _converter_data(df[col])
    return df


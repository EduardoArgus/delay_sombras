"""Correção de coordenadas, cálculo de atraso, faixas de latência e rankings."""

import numpy as np
import pandas as pd

# Região onde as coordenadas são consideradas válidas (Brasil com pequena margem).
# Se a operação rodar fora do Brasil, amplie estes limites.
LAT_MIN, LAT_MAX = -34.5, 5.5
LON_MIN, LON_MAX = -74.5, -28.5

# Atrasos negativos menores que isto (em segundos) são tratados como diferença de
# relógio e viram 0; maiores que isto vão para a categoria "Inconsistente".
TOLERANCIA_NEGATIVO_S = 60

CAT_INCONSISTENTE = "Inconsistente (chegou antes de gerar)"
COR_INCONSISTENTE = "#9e9e9e"


# --------------------------------------------------------------------------- #
# Coordenadas
# --------------------------------------------------------------------------- #
def _para_numero(serie: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(serie):
        return serie.astype(float)
    texto = serie.astype("string").str.strip().str.replace(",", ".", regex=False)
    return pd.to_numeric(texto, errors="coerce").astype(float)


def _corrigir_escala(valores: pd.Series, minimo: float, maximo: float) -> tuple[pd.Series, pd.Series]:
    """Coordenadas gravadas sem o ponto decimal (ex.: -23550520) são divididas por
    10, 100, 1000... até caírem dentro da região válida. Fica a primeira divisão que
    cai na região; o que nunca cair nela vira NaN em vez de virar um ponto errado.
    Devolve os valores corrigidos e o expoente usado em cada linha.
    """
    valores = valores.where(valores != 0)
    resultado = pd.Series(np.nan, index=valores.index)
    expoentes = pd.Series(np.nan, index=valores.index)
    for expoente in range(10):
        candidato = valores / 10 ** expoente
        ok = resultado.isna() & candidato.between(minimo, maximo)
        resultado[ok] = candidato[ok]
        expoentes[ok] = expoente
    return resultado, expoentes


def corrigir_coordenadas(df: pd.DataFrame) -> pd.DataFrame:
    """Corrige a escala das coordenadas.

    A longitude no Brasil sempre tem dois dígitos antes da vírgula (28 a 74), então
    a escala dela não é ambígua. Já a latitude é: -3123456 pode ser -3,12 (Manaus) ou
    -31,2. Por isso a latitude usa primeiro o mesmo fator da longitude da mesma linha
    (os equipamentos gravam as duas com a mesma precisão) e só cai na busca
    independente quando esse fator não serve.
    """
    df = df.copy()
    lat_bruta = _para_numero(df["Latitude"])
    lon, exp_lon = _corrigir_escala(_para_numero(df["Longitude"]), LON_MIN, LON_MAX)
    lat_mesmo_fator = lat_bruta / np.power(10.0, exp_lon)
    lat_independente, _ = _corrigir_escala(lat_bruta, LAT_MIN, LAT_MAX)
    usa_mesmo_fator = lat_mesmo_fator.between(LAT_MIN, LAT_MAX) & (lat_bruta != 0)
    df["Latitude"] = lat_mesmo_fator.where(usa_mesmo_fator, lat_independente)
    df["Longitude"] = lon
    sem_par = df["Latitude"].isna() | df["Longitude"].isna()
    df.loc[sem_par, ["Latitude", "Longitude"]] = np.nan
    return df


# --------------------------------------------------------------------------- #
# Atraso
# --------------------------------------------------------------------------- #
def calcular_atrasos(df: pd.DataFrame, ajuste_fuso_h: dict[str, float] | None = None) -> pd.DataFrame:
    """Calcula o atraso entre gerar e receber o alarme.

    ajuste_fuso_h: horas somadas à hora de chegada de cada fornecedor, para quando
    o fornecedor grava a chegada em outro fuso (ex.: UTC) que a hora do alarme.
    """
    df = df.copy()
    if ajuste_fuso_h:
        horas = df["Fornecedor"].map(ajuste_fuso_h).fillna(0).astype(float)
        df["Hora_chegada_alarme"] = df["Hora_chegada_alarme"] + pd.to_timedelta(horas, unit="h")

    segundos = (df["Hora_chegada_alarme"] - df["Hora_alarme"]).dt.total_seconds()
    df["Inconsistente"] = segundos < -TOLERANCIA_NEGATIVO_S
    segundos = segundos.clip(lower=0)

    df["Delay_Minutos"] = np.floor(segundos / 60).astype(int)
    df["Delay_Horas"] = (segundos / 3600).round(1)
    df["Delay_Dias"] = (segundos / 86400).round(2)
    return df


def remover_duplicados(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Remove o mesmo evento vindo em duas planilhas (períodos sobrepostos)."""
    chave = ["Fornecedor", "Frota", "Evento", "Hora_alarme"]
    antes = len(df)
    df = df.drop_duplicates(subset=chave)
    return df, antes - len(df)


# --------------------------------------------------------------------------- #
# Faixas de latência
# --------------------------------------------------------------------------- #
def montar_faixas(regras: list[dict], cor_critico: str) -> tuple[list[float], list[str], dict[str, str]]:
    """A partir das regras [{'max': 5, 'cor': '#..'}, ...] devolve os limites para
    pd.cut, os nomes das faixas (em ordem) e a cor de cada faixa.
    Limites repetidos são ignorados (vale a primeira cor).
    """
    vistos: dict[int, str] = {}
    for regra in sorted(regras, key=lambda r: int(r["max"])):
        vistos.setdefault(int(regra["max"]), regra["cor"])

    limites = [-np.inf]
    nomes: list[str] = []
    cores: dict[str, str] = {}
    anterior = None
    for maximo, cor in vistos.items():
        nome = f"Até {maximo} min" if anterior is None else f"De {anterior + 1} a {maximo} min"
        limites.append(maximo)
        nomes.append(nome)
        cores[nome] = cor
        anterior = maximo

    nome_critico = f"Crítico (acima de {anterior if anterior is not None else 0} min)"
    limites.append(np.inf)
    nomes.append(nome_critico)
    cores[nome_critico] = cor_critico
    return limites, nomes, cores


def categorizar(df: pd.DataFrame, limites: list[float], nomes: list[str]) -> pd.DataFrame:
    df = df.copy()
    categoria = pd.cut(df["Delay_Minutos"], bins=limites, labels=nomes, right=True)
    categoria = categoria.cat.add_categories([CAT_INCONSISTENTE])
    categoria[df["Inconsistente"]] = CAT_INCONSISTENTE
    df["Categoria_Delay"] = categoria
    return df


def hex_para_rgba(cor_hex: str, alfa: int = 200) -> list[int]:
    cor_hex = cor_hex.lstrip("#")
    return [int(cor_hex[i:i + 2], 16) for i in (0, 2, 4)] + [alfa]


# --------------------------------------------------------------------------- #
# Rankings
# --------------------------------------------------------------------------- #
def montar_ranking(df: pd.DataFrame, chaves: list[str], cat_critica: str) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()
    base = df.assign(_critico=(df["Categoria_Delay"] == cat_critica).astype(int))
    rank = base.groupby(chaves, as_index=False, observed=True).agg(
        Total_Eventos=("Delay_Minutos", "count"),
        Qtd_Criticos=("_critico", "sum"),
        Media_Delay_Min=("Delay_Minutos", "mean"),
        Maior_Delay_Min=("Delay_Minutos", "max"),
    )
    rank["Pct_Critico"] = (rank["Qtd_Criticos"] / rank["Total_Eventos"] * 100).round(1)
    rank["Media_Delay_Min"] = rank["Media_Delay_Min"].round(1)
    return rank.sort_values(
        ["Qtd_Criticos", "Pct_Critico", "Media_Delay_Min"], ascending=False
    ).reset_index(drop=True)


def distribuicao(df: pd.DataFrame, categorias: list[str]) -> pd.DataFrame:
    """Quantidade e % de eventos em cada faixa."""
    contagem = df["Categoria_Delay"].value_counts().reindex(categorias, fill_value=0)
    total = int(contagem.sum())
    pct = (contagem / total * 100) if total else contagem * 0.0
    return pd.DataFrame({"Faixa": categorias, "Eventos": contagem.values, "Pct": pct.round(1).values})

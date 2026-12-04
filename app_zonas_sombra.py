"""Dashboard de Zonas de Sombra e Latência de telemetria.

Executar com:  streamlit run app.py
"""

import io
import json
import uuid
from urllib.parse import quote

import numpy as np
import pandas as pd
import pydeck as pdk
import streamlit as st

from carregamento import converter_datas, ler_arquivo, padronizar
from processamento import (
    CAT_INCONSISTENTE, COR_INCONSISTENTE, calcular_atrasos, categorizar,
    corrigir_coordenadas, distribuicao, hex_para_rgba, montar_faixas,
    montar_ranking, marcar_duplicados, CRITERIOS_DUPLICADO,
)
from relatorio import gerar_pdf

st.set_page_config(page_title="Zonas de Sombra - Telemetria", page_icon="🚚", layout="wide")

# --------------------------------------------------------------------------- #
# Mapas base (Esri: gratuito com atribuição; uso comercial pede conta ArcGIS)
# --------------------------------------------------------------------------- #
_ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services/{}/MapServer/tile/{{z}}/{{y}}/{{x}}"
MAPAS_BASE = {
    "Híbrido (satélite + vias e nomes)": [
        _ESRI.format("World_Imagery"),
        _ESRI.format("Reference/World_Transportation"),
        _ESRI.format("Reference/World_Boundaries_and_Places"),
    ],
    "Satélite": [_ESRI.format("World_Imagery")],
    "Ruas": [_ESRI.format("World_Street_Map")],
}
ATRIBUICAO_MAPA = "Mapa base © Esri, Maxar, Earthstar Geographics, HERE, Garmin e colaboradores."
MAX_PONTOS_MAPA = 50_000
FORMATO_DATA = "%d/%m/%Y %H:%M:%S"
REGRAS_PADRAO = [{"max": 5, "cor": "#00b050"}, {"max": 30, "cor": "#ffc000"}]


@st.cache_data(show_spinner=False, max_entries=50)
def carregar_arquivo(nome: str, conteudo: bytes):
    """Lê e padroniza um arquivo. Fica em cache: só relê se o arquivo mudar."""
    bruto = ler_arquivo(nome, conteudo)
    df, fornecedor = padronizar(bruto)
    if df is not None:
        df["Arquivo"] = nome
    return df, fornecedor, len(bruto)


def nova_regra(maximo: int, cor: str) -> dict:
    return {"id": uuid.uuid4().hex, "max": maximo, "cor": cor}


def calcular_visao(pontos: pd.DataFrame) -> pdk.ViewState:
    """Centraliza e ajusta o zoom para caber 96% dos pontos."""
    if pontos.empty:
        return pdk.ViewState(latitude=-15.0, longitude=-50.0, zoom=3.5)
    lon_min, lon_max = pontos["Longitude"].quantile([0.02, 0.98])
    lat_min, lat_max = pontos["Latitude"].quantile([0.02, 0.98])
    extensao = max(lon_max - lon_min, (lat_max - lat_min) * 1.4, 0.01)
    zoom = float(np.clip(np.log2(360 / extensao) - 0.6, 3, 15))
    return pdk.ViewState(latitude=(lat_min + lat_max) / 2, longitude=(lon_min + lon_max) / 2, zoom=zoom)


def estilo_mapa(urls: list[str]) -> str:
    """Estilo de mapa base feito só de camadas raster (empilhadas na ordem da lista).

    O mapa base desenha os tiles de imagem; a TileLayer do pydeck sozinha não desenha
    imagens (ela baixa os tiles, mas não há como dizer a ela para criar um bitmap).
    O Streamlit só aceita o estilo como URL, então o JSON vai embutido numa URL data:.
    """
    fontes = {f"base{i}": {"type": "raster", "tiles": [url], "tileSize": 256, "maxzoom": 19}
              for i, url in enumerate(urls)}
    estilo = {
        "version": 8,
        "sources": fontes,
        "layers": [{"id": nome, "type": "raster", "source": nome} for nome in fontes],
    }
    return "data:application/json;charset=utf-8," + quote(json.dumps(estilo))


def legenda_html(cores: dict[str, str]) -> str:
    itens = "".join(
        f"<span style='display:inline-flex;align-items:center;margin-right:18px;'>"
        f"<span style='width:12px;height:12px;border-radius:50%;background:{cor};"
        f"border:1px solid #333;margin-right:6px;'></span>{nome}</span>"
        for nome, cor in cores.items()
    )
    return f"<div style='font-size:0.85rem;margin:4px 0 12px;'>{itens}</div>"


def para_excel(df: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Eventos")
    return buffer.getvalue()


# =========================================================================== #
# Barra lateral
# =========================================================================== #
with st.sidebar:
    st.header("Configurações")
    arquivos = st.file_uploader(
        "Arraste suas planilhas aqui (pode ser mais de uma)",
        type=["xlsx", "xls", "csv"], accept_multiple_files=True,
    )

    st.divider()
    st.subheader("🎨 Faixas de latência")

    if "regras" not in st.session_state:
        st.session_state.regras = [nova_regra(r["max"], r["cor"]) for r in REGRAS_PADRAO]

    # Cada faixa tem um ID fixo: excluir uma não troca os valores das outras.
    for regra in st.session_state.regras:
        rid = regra["id"]
        c1, c2, c3 = st.columns([2, 1, 1], vertical_alignment="bottom")
        regra["max"] = int(c1.number_input("Até (min):", min_value=0, step=1, value=int(regra["max"]), key=f"max_{rid}"))
        regra["cor"] = c2.color_picker("Cor", value=regra["cor"], key=f"cor_{rid}")
        if c3.button("❌", key=f"del_{rid}", help="Remover esta faixa"):
            st.session_state.regras = [r for r in st.session_state.regras if r["id"] != rid]
            st.rerun()

    if st.button("➕ Adicionar faixa"):
        maiores = [r["max"] for r in st.session_state.regras]
        st.session_state.regras.append(nova_regra(max(maiores) + 10 if maiores else 5, "#0070c0"))
        st.rerun()

    cor_critico = st.color_picker("Cor acima do máximo (crítico)", value="#ff0000")

    limites, faixas, cores_faixas = montar_faixas(st.session_state.regras, cor_critico)
    cores_todas = {**cores_faixas, CAT_INCONSISTENTE: COR_INCONSISTENTE}
    cat_critica = faixas[-1]

    st.divider()
    st.subheader("🗺️ Mapa")
    mapa_base = st.selectbox("Mapa base:", list(MAPAS_BASE))
    categorias_visiveis = st.multiselect(
        "Faixas exibidas no mapa e na tabela:", options=list(cores_todas), default=faixas,
    )

st.title("🚚 Dashboard de Zonas de Sombra e Latência")
st.caption("Faça o upload de uma ou mais bases (Pargus, FT-Cloud, Hat-Cloud) ao mesmo tempo.")

if not arquivos:
    st.info("Aguardando upload da(s) planilha(s)...")
    st.stop()

# =========================================================================== #
# Carregamento e preparação
# =========================================================================== #
avisos: list[str] = []
partes: list[pd.DataFrame] = []
with st.spinner("Lendo e padronizando as bases dos fornecedores..."):
    for arquivo in arquivos:
        try:
            df_arq, fornecedor, linhas = carregar_arquivo(arquivo.name, arquivo.getvalue())
        except Exception as erro:  # arquivo corrompido, formato inesperado etc.
            avisos.append(f"❌ **{arquivo.name}**: não foi possível ler o arquivo ({erro}).")
            continue
        if df_arq is None:
            avisos.append(f"⚠️ **{arquivo.name}**: formato não reconhecido (nenhum fornecedor conhecido). Arquivo ignorado.")
            continue
        avisos.append(f"✅ **{arquivo.name}**: {fornecedor}, {linhas} linhas.")
        partes.append(df_arq)

if not partes:
    st.error("Nenhum arquivo pôde ser usado.")
    for aviso in avisos:
        st.markdown(aviso)
    st.stop()

df = converter_datas(pd.concat(partes, ignore_index=True))
total_lido = len(df)
df = df.dropna(subset=["Hora_alarme", "Hora_chegada_alarme"])
sem_data = total_lido - len(df)
df = corrigir_coordenadas(df)

fornecedores = sorted(df["Fornecedor"].unique())
with st.sidebar.expander("⚙️ Ajuste de fuso horário"):
    st.caption(
        "Use se um fornecedor grava a hora de chegada em outro fuso que a hora do alarme "
        "(ex.: chegada em UTC e alarme no horário de Brasília → **-3**)."
    )
    ajuste_fuso = {
        f: st.number_input(f"{f} (horas)", min_value=-12.0, max_value=12.0, value=0.0, step=0.5, key=f"fuso_{f}")
        for f in fornecedores
    }

df = calcular_atrasos(df, ajuste_fuso)
df = categorizar(df, limites, faixas)

if df.empty:
    st.error("Nenhuma linha tem hora do alarme e hora de chegada válidas.")
    st.stop()

with st.expander("🔎 Qualidade dos dados", expanded=bool(sem_data or any(a.startswith(("⚠️", "❌")) for a in avisos))):
    for aviso in avisos:
        st.markdown(aviso)
    st.markdown(
        f"- Linhas descartadas por data/hora inválida: **{sem_data}**\n"
        f"- Eventos sem coordenada válida (ficam fora do mapa): **{int(df['Latitude'].isna().sum())}**\n"
        f"- Eventos com chegada antes da geração (fuso/relógio): **{int(df['Inconsistente'].sum())}**"
    )

# =========================================================================== #
# Filtros
# =========================================================================== #
st.divider()
data_min = df["Hora_alarme"].dt.date.min()
data_max = df["Hora_alarme"].dt.date.max()

c1, c2, c3, c4 = st.columns(4)
periodo = c1.date_input("Período:", value=(data_min, data_max), min_value=data_min, max_value=data_max, format="DD/MM/YYYY")
sel_forn = c2.multiselect("Fornecedor:", fornecedores, placeholder="Todos")
sel_ops = c3.multiselect("Operação:", sorted(df["Operação"].unique()), placeholder="Todas")
sel_frotas = c4.multiselect("Frota:", sorted(df["Frota"].unique()), placeholder="Todas")

MODOS_DUPLICADO = {
    "Contar uma vez": "Cada evento repetido entra só uma vez (as cópias extras ficam de fora).",
    "Incluir cópias": "Mostra todas as linhas, inclusive as cópias extras.",
    "Só duplicados": "Mostra apenas os eventos que têm cópia (todas as cópias de cada grupo).",
}
c5, c6 = st.columns([1, 1])
modo_dup = c5.radio(
    "Eventos duplicados:", list(MODOS_DUPLICADO), horizontal=True,
    help="\n\n".join(f"**{k}**: {v}" for k, v in MODOS_DUPLICADO.items()),
)
criterio_dup = c6.selectbox(
    "Critério de duplicado:", list(CRITERIOS_DUPLICADO),
    help="O que precisa ser igual para duas linhas contarem como o mesmo evento. "
         "A Pargus grava a hora só até o minuto: no segundo critério, eventos diferentes "
         "do mesmo minuto também viram 'duplicados'.",
)
df = marcar_duplicados(df, CRITERIOS_DUPLICADO[criterio_dup])

datas = df["Hora_alarme"].dt.date
if isinstance(periodo, tuple) and len(periodo) == 2:
    inicio, fim = periodo
elif isinstance(periodo, tuple) and len(periodo) == 1:
    inicio = fim = periodo[0]
else:
    inicio = fim = periodo

filtro = (datas >= inicio) & (datas <= fim)
if sel_forn:
    filtro &= df["Fornecedor"].isin(sel_forn)
if sel_ops:
    filtro &= df["Operação"].isin(sel_ops)
if sel_frotas:
    filtro &= df["Frota"].isin(sel_frotas)
df_selecao = df[filtro]  # filtros aplicados, com todas as cópias
if modo_dup == "Contar uma vez":
    df_filtrado = df_selecao[~df_selecao["Duplicado"]]
elif modo_dup == "Só duplicados":
    df_filtrado = df_selecao[df_selecao["Copias"] > 1]
else:
    df_filtrado = df_selecao

descricao_filtros = [
    f"Período: {inicio:%d/%m/%Y} a {fim:%d/%m/%Y}",
    f"Fornecedores: {', '.join(sel_forn) if sel_forn else 'todos'}",
    f"Operações: {', '.join(map(str, sel_ops)) if sel_ops else 'todas'}",
    f"Frotas: {', '.join(map(str, sel_frotas)) if sel_frotas else 'todas'}",
    f"Duplicados: {modo_dup.lower()} (critério: {criterio_dup.lower()})",
    f"Total de eventos: {len(df_filtrado)}",
]

if df_filtrado.empty:
    if modo_dup == "Só duplicados":
        st.success("Nenhum evento duplicado com estes filtros e este critério.")
    else:
        st.warning("Nenhum evento com os filtros selecionados.")
    st.stop()

# =========================================================================== #
# Indicadores
# =========================================================================== #
st.subheader("Distribuição de latência")
k1, k2, k3, k4 = st.columns(4)
k1.metric("Eventos", f"{len(df_filtrado):,}".replace(",", "."), border=True)
k2.metric("Veículos", df_filtrado["Frota"].nunique(), border=True)
k3.metric("Atraso mediano", f"{df_filtrado['Delay_Minutos'].median():.0f} min", border=True)
k4.metric("Com coordenada válida", f"{df_filtrado['Latitude'].notna().mean() * 100:.1f}%", border=True)

categorias_kpi = faixas + ([CAT_INCONSISTENTE] if df_filtrado["Inconsistente"].any() else [])
dist = distribuicao(df_filtrado, categorias_kpi)
for coluna, linha in zip(st.columns(len(dist)), dist.itertuples()):
    coluna.metric(linha.Faixa, f"{linha.Pct:.1f}%", f"{linha.Eventos} eventos", delta_color="off", border=True)

# =========================================================================== #
# Mapa
# =========================================================================== #
st.divider()
st.subheader("Mapa de áreas críticas")

df_mapa = df_filtrado[df_filtrado["Categoria_Delay"].isin(categorias_visiveis)]
df_coord = df_mapa.dropna(subset=["Latitude", "Longitude"])

pontos = df_coord[["Longitude", "Latitude", "Fornecedor", "Frota", "Operação", "Evento",
                   "Categoria_Delay", "Delay_Minutos", "Hora_alarme", "Hora_chegada_alarme"]].copy()
if len(pontos) > MAX_PONTOS_MAPA:
    st.caption(f"Muitos pontos: o mapa mostra os {MAX_PONTOS_MAPA:,} eventos de maior atraso.".replace(",", "."))
    pontos = pontos.nlargest(MAX_PONTOS_MAPA, "Delay_Minutos")
# Os mais atrasados são desenhados por último, ficando por cima.
pontos = pontos.sort_values("Delay_Minutos")
pontos["Categoria_Delay"] = pontos["Categoria_Delay"].astype(str)
pontos["color"] = pontos["Categoria_Delay"].map(lambda c: hex_para_rgba(cores_todas[c]))
pontos["Gerado"] = pontos.pop("Hora_alarme").dt.strftime(FORMATO_DATA)
pontos["Chegada"] = pontos.pop("Hora_chegada_alarme").dt.strftime(FORMATO_DATA)

camadas = [
    pdk.Layer(
        "ScatterplotLayer",
        pontos,
        pickable=True,
        opacity=0.85,
        stroked=True,
        filled=True,
        radius_scale=20,
        radius_min_pixels=4,
        radius_max_pixels=15,
        line_width_min_pixels=1,
        get_position="[Longitude, Latitude]",
        get_radius="Delay_Minutos",
        get_fill_color="color",
        get_line_color=[0, 0, 0],
    )
]
tooltip = {
    "html": (
        "<b>{Frota}</b> · {Fornecedor}<br/>Operação: {Operação}<br/>Evento: {Evento}<br/>"
        "Faixa: {Categoria_Delay}<br/>Atraso: <b>{Delay_Minutos} min</b><br/>"
        "Gerado em: {Gerado}<br/>Chegou em: {Chegada}"
    ),
    "style": {"fontSize": "12px"},
}
st.pydeck_chart(
    pdk.Deck(
        layers=camadas,
        initial_view_state=calcular_visao(pontos),
        tooltip=tooltip,
        map_style=estilo_mapa(MAPAS_BASE[mapa_base]),
    ),
    height=600,
)
st.markdown(legenda_html({c: cores_todas[c] for c in categorias_visiveis}), unsafe_allow_html=True)
st.caption(f"{len(df_coord)} eventos no mapa (de {len(df_mapa)} nas faixas selecionadas). {ATRIBUICAO_MAPA}")

# =========================================================================== #
# Rankings
# =========================================================================== #
st.divider()
st.subheader("📊 Ranking de criticidade")
st.caption(f"Crítico = faixa **{cat_critica}**. Ordenado por quantidade de críticos, % crítico e atraso médio.")

config_rank = {
    "Pct_Critico": st.column_config.ProgressColumn(
        "% Crítico", help="Porcentagem de eventos na faixa crítica",
        format="%.1f%%", min_value=0, max_value=100,
    ),
    "Total_Eventos": "Total",
    "Qtd_Criticos": "Críticos",
    "Media_Delay_Min": "Média (min)",
    "Maior_Delay_Min": "Máx (min)",
}
rank_veiculos = montar_ranking(df_filtrado, ["Frota", "Operação", "Fornecedor"], cat_critica)
rank_eventos = montar_ranking(df_filtrado, ["Evento", "Fornecedor"], cat_critica)

r1, r2 = st.columns(2)
with r1:
    st.markdown("**🚛 Veículos**")
    st.dataframe(rank_veiculos, hide_index=True, column_config=config_rank)
with r2:
    st.markdown("**⚠️ Tipos de evento**")
    st.dataframe(rank_eventos, hide_index=True, column_config=config_rank)

# =========================================================================== #
# Duplicados
# =========================================================================== #
st.divider()
dups = df_selecao[df_selecao["Copias"] > 1].sort_values(["Grupo_Duplicado", "Copia_N"])
n_grupos = dups["Grupo_Duplicado"].nunique()
n_extras = int(dups["Duplicado"].sum())
with st.expander(f"🔁 Eventos duplicados: {n_grupos} grupos, {n_extras} cópias extras", expanded=False):
    st.caption(
        f"Critério: **{criterio_dup}**. Cada grupo reúne as linhas consideradas o mesmo evento; "
        "a cópia 1 é a que vale no modo *Contar uma vez*. Respeita os filtros de período, "
        "fornecedor, operação e frota (não as faixas do mapa)."
    )
    if dups.empty:
        st.success("Nenhum evento duplicado na seleção.")
    else:
        tabela_dups = dups[[
            "Grupo_Duplicado", "Copia_N", "Copias", "Arquivo", "Fornecedor", "Operação", "Frota", "Evento",
            "Hora_alarme", "Hora_chegada_alarme", "Delay_Minutos", "Latitude", "Longitude",
        ]]
        st.dataframe(
            tabela_dups,
            hide_index=True,
            column_config={
                "Grupo_Duplicado": "Grupo",
                "Copia_N": "Cópia",
                "Copias": "Cópias no grupo",
                "Hora_alarme": st.column_config.DatetimeColumn("Gerado em", format="DD/MM/YYYY HH:mm:ss"),
                "Hora_chegada_alarme": st.column_config.DatetimeColumn("Chegou em", format="DD/MM/YYYY HH:mm:ss"),
                "Delay_Minutos": "Atraso (min)",
            },
        )
        st.download_button(
            "📥 Baixar duplicados (CSV)",
            data=lambda: tabela_dups.to_csv(index=False, sep=";", decimal=",", encoding="utf-8-sig", date_format=FORMATO_DATA),
            file_name="eventos_duplicados.csv", mime="text/csv",
        )

# =========================================================================== #
# Tabela geral e downloads
# =========================================================================== #
st.divider()
st.subheader("📋 Registro geral de eventos (faixas selecionadas)")

df_tabela = (
    df_mapa[["Fornecedor", "Operação", "Frota", "Evento", "Hora_alarme", "Hora_chegada_alarme",
             "Categoria_Delay", "Delay_Minutos", "Delay_Horas", "Delay_Dias", "Latitude", "Longitude",
             "Duplicado", "Grupo_Duplicado", "Arquivo"]]
    .sort_values("Delay_Minutos", ascending=False)
    .assign(Categoria_Delay=lambda d: d["Categoria_Delay"].astype(str))
)

# Os arquivos só são gerados quando o botão é clicado (data=função).
d1, d2, d3 = st.columns(3)
d1.download_button(
    "📥 Relatório em PDF",
    data=lambda: gerar_pdf(df_coord, dist, cores_todas, rank_veiculos, rank_eventos, descricao_filtros),
    file_name="relatorio_zonas_sombra.pdf", mime="application/pdf", type="primary", width="stretch",
)
d2.download_button(
    "📥 Tabela em Excel (.xlsx)",
    data=lambda: para_excel(df_tabela),
    file_name="registro_eventos_zonas_sombra.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch",
)
d3.download_button(
    "📥 Tabela em CSV",
    data=lambda: df_tabela.to_csv(index=False, sep=";", decimal=",", encoding="utf-8-sig", date_format=FORMATO_DATA),
    file_name="registro_eventos_zonas_sombra.csv", mime="text/csv", width="stretch",
)

st.dataframe(
    df_tabela,
    hide_index=True,
    column_config={
        "Hora_alarme": st.column_config.DatetimeColumn("Gerado em", format="DD/MM/YYYY HH:mm:ss"),
        "Hora_chegada_alarme": st.column_config.DatetimeColumn("Chegou em", format="DD/MM/YYYY HH:mm:ss"),
        "Categoria_Delay": "Faixa",
        "Delay_Minutos": "Atraso (min)",
        "Delay_Horas": "Atraso (h)",
        "Delay_Dias": "Atraso (dias)",
        "Duplicado": st.column_config.CheckboxColumn("Cópia extra", help="Linha repetida de outro evento"),
        "Grupo_Duplicado": "Grupo dup.",
    },
)

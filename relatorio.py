"""Geração do relatório em PDF (resumo, mapa de calor e rankings)."""

import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402

TAMANHO_PAGINA = (11.69, 8.27)  # A4 paisagem, em polegadas
COLUNAS_RANK = {
    "Frota": "Frota",
    "Operação": "Operação",
    "Evento": "Evento",
    "Fornecedor": "Fornecedor",
    "Total_Eventos": "Total",
    "Qtd_Criticos": "Críticos",
    "Pct_Critico": "% Crítico",
    "Media_Delay_Min": "Média (min)",
    "Maior_Delay_Min": "Máx (min)",
}


def _encurtar(valor, limite: int = 28) -> str:
    texto = str(valor)
    return texto if len(texto) <= limite else texto[: limite - 1] + "…"


def _tabela(ax, df: pd.DataFrame, titulo: str, linhas: int = 15) -> None:
    ax.axis("off")
    ax.set_title(titulo, fontsize=12, fontweight="bold", loc="left")
    if df.empty:
        ax.text(0.5, 0.5, "Sem dados.", ha="center", va="center")
        return
    top = df.head(linhas).copy()
    top["Pct_Critico"] = top["Pct_Critico"].map(lambda v: f"{v:.1f}%")
    top = top[[c for c in COLUNAS_RANK if c in top.columns]]
    celulas = [[_encurtar(v) for v in linha] for linha in top.values]
    altura = (len(celulas) + 1) / (linhas + 1)
    tabela = ax.table(
        cellText=celulas,
        colLabels=[COLUNAS_RANK[c] for c in top.columns],
        cellLoc="center",
        # Fica dentro da área reservada (sem invadir a outra tabela); altura fixa por linha.
        bbox=[0, 1 - altura, 1, altura],
    )
    tabela.auto_set_font_size(False)
    tabela.set_fontsize(7.5)
    for (linha, _), celula in tabela.get_celld().items():
        if linha == 0:
            celula.set_facecolor("#404040")
            celula.set_text_props(color="white", fontweight="bold")
        elif linha % 2 == 0:
            celula.set_facecolor("#f2f2f2")


def gerar_pdf(
    df_coord: pd.DataFrame,
    dist: pd.DataFrame,
    cores_faixas: dict[str, str],
    rank_veic: pd.DataFrame,
    rank_ev: pd.DataFrame,
    descricao_filtros: list[str],
) -> bytes:
    buffer = io.BytesIO()
    with PdfPages(buffer) as pdf:
        # --- Página 1: resumo ---
        fig = plt.figure(figsize=TAMANHO_PAGINA)
        fig.suptitle("Relatório de Zonas de Sombra e Latência", fontsize=18, fontweight="bold", x=0.06, ha="left", y=0.95)
        fig.text(0.06, 0.88, "\n".join(descricao_filtros), fontsize=10, va="top", linespacing=1.6)

        ax = fig.add_axes([0.32, 0.12, 0.6, 0.5])
        if dist["Eventos"].sum() > 0:
            cores = [cores_faixas.get(f, "#999999") for f in dist["Faixa"]]
            barras = ax.barh(dist["Faixa"], dist["Pct"], color=cores, edgecolor="#333333", linewidth=0.5)
            ax.invert_yaxis()
            for barra, pct, qtd in zip(barras, dist["Pct"], dist["Eventos"]):
                ax.text(barra.get_width() + 0.8, barra.get_y() + barra.get_height() / 2,
                        f"{pct:.1f}%  ({qtd} eventos)", va="center", fontsize=9)
            ax.set_xlim(0, max(100, dist["Pct"].max() + 15))
            ax.set_xlabel("% dos eventos")
            ax.set_title("Distribuição por faixa de atraso", loc="left", fontsize=12, fontweight="bold")
            ax.spines[["top", "right"]].set_visible(False)
        else:
            ax.axis("off")
            ax.text(0.5, 0.5, "Sem eventos na seleção.", ha="center", va="center")
        pdf.savefig(fig)
        plt.close(fig)

        # --- Página 2: mapa de calor ---
        fig, ax = plt.subplots(figsize=TAMANHO_PAGINA)
        if not df_coord.empty:
            hb = ax.hexbin(
                df_coord["Longitude"], df_coord["Latitude"],
                C=df_coord["Delay_Minutos"], reduce_C_function=np.mean,
                gridsize=35, cmap="YlOrRd", mincnt=1, alpha=0.9,
            )
            fig.colorbar(hb, ax=ax).set_label("Atraso médio (min)")
            ax.set_aspect("equal", adjustable="datalim")
            ax.set_xlabel("Longitude")
            ax.set_ylabel("Latitude")
            ax.grid(True, linestyle="--", alpha=0.4)
        else:
            ax.axis("off")
            ax.text(0.5, 0.5, "Sem coordenadas válidas para gerar o mapa.", ha="center", va="center", fontsize=12)
        ax.set_title("Mapa de calor de latência (zonas de sombra)", fontsize=14, fontweight="bold")
        fig.tight_layout()
        pdf.savefig(fig)
        plt.close(fig)

        # --- Página 3: rankings ---
        fig = plt.figure(figsize=TAMANHO_PAGINA)
        ax1 = fig.add_axes([0.04, 0.53, 0.92, 0.40])
        ax2 = fig.add_axes([0.04, 0.05, 0.92, 0.40])
        _tabela(ax1, rank_veic, "Top 15 veículos mais críticos")
        _tabela(ax2, rank_ev, "Top 15 tipos de evento mais críticos")
        pdf.savefig(fig)
        plt.close(fig)

    return buffer.getvalue()

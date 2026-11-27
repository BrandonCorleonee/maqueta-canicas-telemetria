"""
Tema visual para Streamlit inspirado en las Human Interface Guidelines de Apple.

Nota: es una aproximación web hecha con CSS nativo. No es un sistema ni un
material oficial de Apple. El efecto de vidrio de la barra lateral usa
backdrop-filter y tiene respaldo sólido para prefers-reduced-transparency.
"""
import html

import streamlit as st

PALETA = {
    "azul": "#0071e3",
    "verde": "#34c759",
    "naranja": "#ff9f0a",
    "rojo": "#ff3b30",
    "gris": "#8e8e93",
}

_CSS = """
<style>
:root{
  --fondo:#f5f5f7; --tarjeta:#ffffff; --tinta:#1d1d1f; --tinta-2:#6e6e73;
  --linea:rgba(0,0,0,.08); --azul:#0071e3; --azul-hover:#0077ed;
  --verde:#34c759; --radio:18px;
  --sombra:0 1px 2px rgba(0,0,0,.04),0 8px 24px rgba(0,0,0,.05);
  --fuente:-apple-system,BlinkMacSystemFont,"SF Pro Display","SF Pro Text","Helvetica Neue","Segoe UI",Roboto,Arial,sans-serif;
}
.stApp{background:var(--fondo);color:var(--tinta);font-family:var(--fuente);-webkit-font-smoothing:antialiased}
html,body,.stMarkdown,button,input,textarea,select{font-family:var(--fuente)!important}
header[data-testid="stHeader"]{background:transparent}
#MainMenu,footer{visibility:hidden}
.block-container{max-width:1240px;padding-top:2.4rem;padding-bottom:4rem}

/* Encabezado grande, como las pantallas de ajustes de Apple */
.hero{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;margin:0 0 1.8rem}
.hero h1{font-size:2.7rem;font-weight:700;letter-spacing:-.03em;line-height:1.05;margin:0;padding:0}
.hero p{color:var(--tinta-2);font-size:1.05rem;margin:.45rem 0 0}
.pill{display:inline-flex;align-items:center;gap:8px;padding:6px 14px;border-radius:980px;background:var(--tarjeta);border:1px solid var(--linea);font-size:.85rem;font-weight:500;white-space:nowrap}
.pill i{width:8px;height:8px;border-radius:50%;background:#c7c7cc;display:inline-block}
.pill.on i{background:var(--verde);box-shadow:0 0 0 4px rgba(52,199,89,.18)}

h1,h2,h3{letter-spacing:-.022em;font-weight:600;color:var(--tinta)}
h2{font-size:1.65rem}h3{font-size:1.2rem}
.sec{margin:2.4rem 0 .8rem}
.sec h2{margin:0;padding:0}
.sec p{color:var(--tinta-2);margin:.25rem 0 0}

/* Tarjetas de indicadores */
.kpi{background:var(--tarjeta);border:1px solid var(--linea);border-radius:var(--radio);padding:18px 20px;box-shadow:var(--sombra);height:100%}
.kpi .e{font-size:.8rem;color:var(--tinta-2);font-weight:500}
.kpi .v{font-size:2rem;font-weight:600;letter-spacing:-.025em;margin-top:4px;font-variant-numeric:tabular-nums}
.kpi .d{font-size:.8rem;color:var(--tinta-2);margin-top:2px}

/* Paneles: se marcan con panel() y se vuelven tarjetas */
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .panel-marker),
[data-testid="stVerticalBlock"]:has(> .element-container .panel-marker){
  background:var(--tarjeta);border:1px solid var(--linea);border-radius:var(--radio);
  padding:20px 22px;box-shadow:var(--sombra)}
.stMarkdown:has(.panel-marker){display:none}

/* Barra lateral con vidrio (aproximación web) */
section[data-testid="stSidebar"]{background:rgba(255,255,255,.72);
  -webkit-backdrop-filter:saturate(180%) blur(24px);backdrop-filter:saturate(180%) blur(24px);
  border-right:1px solid var(--linea)}
section[data-testid="stSidebar"]>div{background:transparent}

/* Botones en forma de pastilla */
.stButton>button,.stDownloadButton>button{border-radius:980px;border:none;background:rgba(0,0,0,.05);
  color:var(--tinta);font-weight:500;padding:.5rem 1.1rem;transition:background .2s,transform .1s}
.stButton>button:hover,.stDownloadButton>button:hover{background:rgba(0,0,0,.09);color:var(--tinta)}
.stButton>button:active,.stDownloadButton>button:active{transform:scale(.98)}
.stButton>button[kind="primary"],button[data-testid="stBaseButton-primary"]{background:var(--azul);color:#fff}
.stButton>button[kind="primary"]:hover,button[data-testid="stBaseButton-primary"]:hover{background:var(--azul-hover);color:#fff}
.stButton>button:focus-visible{outline:2px solid var(--azul);outline-offset:2px}

/* Pestañas como control segmentado */
.stTabs [data-baseweb="tab-list"]{gap:2px;background:rgba(0,0,0,.05);padding:3px;border-radius:11px;width:fit-content}
.stTabs [data-baseweb="tab"]{height:34px;padding:0 16px;border-radius:8px;background:transparent;color:var(--tinta);font-weight:500}
.stTabs [aria-selected="true"]{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.12)}
.stTabs [data-baseweb="tab-highlight"],.stTabs [data-baseweb="tab-border"]{display:none}

/* Campos, deslizadores, tablas y avisos */
[data-baseweb="select"]>div,[data-baseweb="base-input"]{border-radius:10px!important;border:none!important;background:rgba(0,0,0,.05)!important}
[data-testid="stSlider"] [role="slider"]{background:#fff!important;border:.5px solid rgba(0,0,0,.12);box-shadow:0 1px 4px rgba(0,0,0,.3)}
[data-testid="stDataFrame"]{border-radius:12px;overflow:hidden;border:1px solid var(--linea)}
[data-testid="stAlert"]{border-radius:12px;border:none}
[data-testid="stCode"] pre{border-radius:12px}
hr{border-color:var(--linea)}

@media (prefers-reduced-transparency: reduce){
  section[data-testid="stSidebar"]{background:#fff;-webkit-backdrop-filter:none;backdrop-filter:none}
}
@media (prefers-reduced-motion: reduce){*{transition:none!important}}
</style>
"""


def aplicar_tema():
    st.markdown(_CSS, unsafe_allow_html=True)


def encabezado(titulo, subtitulo, activo=False, estado="Desconectado"):
    clase = "pill on" if activo else "pill"
    st.markdown(
        f'<div class="hero"><div><h1>{html.escape(titulo)}</h1><p>{html.escape(subtitulo)}</p></div>'
        f'<div class="{clase}"><i></i>{html.escape(estado)}</div></div>',
        unsafe_allow_html=True,
    )


def seccion(titulo, texto=""):
    st.markdown(
        f'<div class="sec"><h2>{html.escape(titulo)}</h2><p>{html.escape(texto)}</p></div>',
        unsafe_allow_html=True,
    )


def tarjeta_kpi(etiqueta, valor, detalle=""):
    st.markdown(
        f'<div class="kpi"><div class="e">{html.escape(etiqueta)}</div>'
        f'<div class="v">{html.escape(str(valor))}</div>'
        f'<div class="d">{html.escape(detalle)}</div></div>',
        unsafe_allow_html=True,
    )


def panel():
    """Llamar como primer elemento dentro de un st.container() para dibujarlo como tarjeta."""
    st.markdown('<span class="panel-marker"></span>', unsafe_allow_html=True)

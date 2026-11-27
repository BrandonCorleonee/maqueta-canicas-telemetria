from datetime import datetime, time as dt_time
import math
import random
import sqlite3
import threading
import time
import pandas as pd
import serial
import serial.tools.list_ports
import streamlit as st

from tema_apple import PALETA, aplicar_tema, encabezado, panel, seccion, tarjeta_kpi

DB_FILE = "maqueta_canicas.db"
GRAVEDAD = 9.81
AZUL, VERDE, NARANJA, ROJO, GRIS = (
    PALETA["azul"], PALETA["verde"], PALETA["naranja"], PALETA["rojo"], PALETA["gris"],
)


# ---------------------------------------------------------
# 1. INICIALIZACIÓN DE BASE DE DATOS (SQLite)
# ---------------------------------------------------------
def init_db():
    conn = sqlite3.connect(DB_FILE, timeout=5.0)
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL;")

    # Tabla 1: Lecturas cada segundo desde el Arduino (DATA)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS lecturas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            fecha_hora TEXT,
            t_arduino REAL,
            vueltas REAL,
            rpm REAL,
            canicas INTEGER,
            pwm INTEGER,
            v REAL,
            i REAL,
            p REAL,
            s REAL,
            q REAL,
            fp REAL
        );
    """)

    # Tabla 2: Eventos por cada canica con cálculos físicos/eléctricos implícitos (EVT)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS canicas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            fecha_hora TEXT,
            num INTEGER,
            t_subida REAL,
            t_trayecto REAL,
            t_permanencia REAL,
            pwm INTEGER,
            per REAL,
            tipo TEXT,
            peso_g REAL,
            angulo_deg REAL,
            p_elec_w REAL,
            p_mec_mw REAL,
            eficiencia_pct REAL,
            vel_subida_ms REAL,
            vel_rampa_ms REAL,
            t_rampa_teorico REAL
        );
    """)
    conn.commit()
    conn.close()


# ---------------------------------------------------------
# 2. CONTROLADOR SERIAL, CÁLCULOS IMPLÍCITOS Y SQL
# ---------------------------------------------------------
class MaquetaController:
    def __init__(self):
        self.ser = None
        self.running = False
        self.sim_mode = False
        self.thread = None
        self.lock = threading.Lock()

        # Parámetros controlables desde la computadora
        self.pwm = 60
        self.per = 3.0
        self.estado_run = 1

        # Parámetros físicos de la maqueta (valores base de la guía)
        self.tipo_canica = "Chica (Vidrio 5g)"
        self.peso_g = 5.0
        self.altura_h_cm = 10.0
        self.largo_rampa_cm = 20.0
        self.angulo_rampa_deg = 10.0

        # Últimas mediciones eléctricas recibidas para cruzar con eventos EVT
        self.ultimo_p = 1.50
        self.ultimo_s = 1.70
        self.ultimo_q = 0.80

        # Trazabilidad SQL y serial
        self.ultima_trama = "Esperando conexión..."
        self.ultimo_sql_insert = "Aún no se ejecutan inserciones."
        self.error_msg = ""

    def conectar_serial(self, puerto, baudrate=115200):
        self.desconectar()
        try:
            self.ser = serial.Serial(puerto, baudrate, timeout=1)
            self.ser.dtr = True  # Indispensable para Arduino Micro (ATmega32U4)
            time.sleep(1.5)
            self.running = True
            self.sim_mode = False
            self.error_msg = ""
            self.thread = threading.Thread(target=self._leer_serial_loop, daemon=True)
            self.thread.start()
            return True
        except Exception as e:
            self.error_msg = f"Error al conectar con {puerto}: {e}"
            return False

    def iniciar_simulacion(self):
        self.desconectar()
        self.running = True
        self.sim_mode = True
        self.error_msg = ""
        self.thread = threading.Thread(target=self._simulacion_loop, daemon=True)
        self.thread.start()

    def desconectar(self):
        self.running = False
        self.sim_mode = False
        with self.lock:
            if self.ser and self.ser.is_open:
                try:
                    self.ser.close()
                except Exception:
                    pass
            self.ser = None

    def enviar_comando(self, comando):
        with self.lock:
            if self.ser and self.ser.is_open:
                try:
                    self.ser.write((comando + "\n").encode("utf-8"))
                except Exception as e:
                    self.error_msg = f"Error enviando '{comando}': {e}"

    def actualizar_pwm(self, nuevo_pwm):
        nuevo_pwm = max(10, min(100, int(nuevo_pwm)))
        self.pwm = nuevo_pwm
        self.enviar_comando(f"PWM,{nuevo_pwm}")

    def actualizar_per(self, nueva_per):
        nueva_per = max(0.0, min(15.0, round(float(nueva_per), 1)))
        self.per = nueva_per
        self.enviar_comando(f"PER,{nueva_per}")

    def _calcular_fisica_canica(self, t_subida, t_trayecto):
        m_kg = self.peso_g / 1000.0
        h_m = self.altura_h_cm / 100.0
        l_m = self.largo_rampa_cm / 100.0
        theta_rad = math.radians(self.angulo_rampa_deg)

        t_sub = max(t_subida, 0.01)
        t_tray = max(t_trayecto, 0.01)

        p_mec_w = (m_kg * GRAVEDAD * h_m) / t_sub
        p_mec_mw = p_mec_w * 1000.0

        p_elec = max(self.ultimo_p, 0.001)
        eficiencia_pct = (p_mec_w / p_elec) * 100.0

        vel_subida = h_m / t_sub
        vel_rampa = l_m / t_tray

        a_teorica = (5.0 / 7.0) * GRAVEDAD * math.sin(theta_rad)
        t_teorico = math.sqrt((2.0 * l_m) / max(a_teorica, 0.001))

        return (
            round(p_mec_mw, 3),
            round(eficiencia_pct, 3),
            round(vel_subida, 3),
            round(vel_rampa, 3),
            round(t_teorico, 3),
        )

    def _procesar_trama(self, linea):
        linea = linea.strip()
        if not linea:
            return
        self.ultima_trama = linea
        partes = linea.split(",")

        ahora_ts = time.time()
        ahora_str = datetime.fromtimestamp(ahora_ts).strftime("%Y-%m-%d %H:%M:%S")

        try:
            conn = sqlite3.connect(DB_FILE, timeout=5.0)
            cur = conn.cursor()

            # Trama cada 1 s: DATA,t,vueltas,rpm,canicas,pwm,V,I,P,S,Q
            if partes[0] == "DATA" and len(partes) == 11:
                t_ard = float(partes[1])
                vueltas = float(partes[2])
                rpm = float(partes[3])
                canicas = int(partes[4])
                pwm_val = int(partes[5])
                v = float(partes[6])
                i = float(partes[7])
                p = float(partes[8])
                s = float(partes[9])
                q = float(partes[10])
                fp = round(p / s, 3) if s > 0 else 1.0

                self.ultimo_p = p
                self.ultimo_s = s
                self.ultimo_q = q

                vals = (
                    ahora_ts,
                    ahora_str,
                    t_ard,
                    vueltas,
                    rpm,
                    canicas,
                    pwm_val,
                    v,
                    i,
                    p,
                    s,
                    q,
                    fp,
                )
                cur.execute(
                    """
                    INSERT INTO lecturas (
                        ts, fecha_hora, t_arduino, vueltas, rpm, canicas,
                        pwm, v, i, p, s, q, fp
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    vals,
                )
                conn.commit()
                self.ultimo_sql_insert = (
                    f"INSERT INTO lecturas (fecha_hora, vueltas, rpm, canicas, pwm, v, i, p, s, q, fp) "
                    f"VALUES ('{ahora_str}', {vueltas}, {rpm}, {canicas}, {pwm_val}, {v}, {i}, {p}, {s}, {q}, {fp});"
                )

            # Trama por cada canica que sale: EVT,id,t_subida,t_trayecto,t_permanencia
            elif partes[0] == "EVT" and len(partes) == 5:
                num_c = int(partes[1])
                t_sub = float(partes[2])
                t_tray = float(partes[3])
                t_perm = float(partes[4])

                p_mec_mw, efic_pct, v_sub, v_ramp, t_teo = self._calcular_fisica_canica(t_sub, t_tray)

                vals = (
                    ahora_ts,
                    ahora_str,
                    num_c,
                    t_sub,
                    t_tray,
                    t_perm,
                    self.pwm,
                    self.per,
                    self.tipo_canica,
                    self.peso_g,
                    self.angulo_rampa_deg,
                    round(self.ultimo_p, 3),
                    p_mec_mw,
                    efic_pct,
                    v_sub,
                    v_ramp,
                    t_teo,
                )
                cur.execute(
                    """
                    INSERT INTO canicas (
                        ts, fecha_hora, num, t_subida, t_trayecto, t_permanencia,
                        pwm, per, tipo, peso_g, angulo_deg,
                        p_elec_w, p_mec_mw, eficiencia_pct,
                        vel_subida_ms, vel_rampa_ms, t_rampa_teorico
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    vals,
                )
                conn.commit()
                self.ultimo_sql_insert = (
                    f"INSERT INTO canicas (fecha_hora, num, t_subida, t_trayecto, t_permanencia, pwm, per, peso_g, p_mec_mw, eficiencia_pct) "
                    f"VALUES ('{ahora_str}', {num_c}, {t_sub}, {t_tray}, {t_perm}, {self.pwm}, {self.per}, {self.peso_g}, {p_mec_mw}, {efic_pct});"
                )

            conn.close()
        except Exception as e:
            self.error_msg = f"Error SQL/Parser en '{linea}': {e}"

    def _leer_serial_loop(self):
        while self.running:
            try:
                if self.ser and self.ser.in_waiting > 0:
                    linea = self.ser.readline().decode("utf-8", errors="ignore")
                    self._procesar_trama(linea)
                else:
                    time.sleep(0.02)
            except Exception as e:
                self.error_msg = f"Conexión serial interrumpida: {e}"
                self.running = False

    def _simulacion_loop(self):
        t_sim = 0
        vueltas = 0.0
        canicas = 0
        while self.running and self.sim_mode:
            if self.estado_run == 1:
                t_sim += 1
                factor_carga = 1.0 + (self.peso_g - 5.0) * 0.015
                rpm = round((self.pwm * 0.62) / factor_carga + random.uniform(-1.0, 1.0), 1)
                vueltas = round(vueltas + (rpm / 60.0), 2)

                v = round(5.0 * (self.pwm / 100.0) + random.uniform(-0.04, 0.04), 2)
                i = round((0.11 + (self.pwm / 100.0) * 0.14) * factor_carga + random.uniform(-0.008, 0.008), 3)
                p = round(v * i, 3)
                s = round(p * 1.14, 3)
                q = round(math.sqrt(max(s**2 - p**2, 0.0)), 3)

                trama_data = f"DATA,{t_sim},{vueltas},{rpm},{canicas},{self.pwm},{v},{i},{p},{s},{q}"
                self._procesar_trama(trama_data)

                if t_sim % 4 == 0:
                    canicas += 1
                    num_c = ((canicas - 1) % 5) + 1
                    t_sub = round(60.0 / max(rpm, 5.0) * 0.55, 2)

                    a_teo = (5.0 / 7.0) * GRAVEDAD * math.sin(math.radians(self.angulo_rampa_deg))
                    t_teo = math.sqrt((2.0 * (self.largo_rampa_cm / 100.0)) / max(a_teo, 0.01))
                    t_tray = round(t_teo * 1.28 + random.uniform(-0.02, 0.03), 2)
                    t_perm = round(self.per + random.uniform(0.02, 0.12), 2)

                    trama_evt = f"EVT,{num_c},{t_sub},{t_tray},{t_perm}"
                    self._procesar_trama(trama_evt)

            time.sleep(1.0)


@st.cache_resource
def get_controller():
    init_db()
    return MaquetaController()


# ---------------------------------------------------------
# 3. INTERFAZ (tema inspirado en Apple, ver tema_apple.py)
# ---------------------------------------------------------
st.set_page_config(page_title="Elevador de canicas", layout="wide")
ctrl = get_controller()
aplicar_tema()

estado_txt = ("Simulación" if ctrl.sim_mode else "Conectado") if ctrl.running else "Desconectado"
encabezado("Elevador de canicas", "Control, cálculos físicos y base de datos", ctrl.running, estado_txt)


# Callbacks: actualizan el controlador y el estado del control a la vez.
# Así los botones de preajuste mueven también el deslizador y no se revierten.
def _set_pwm(valor):
    ctrl.actualizar_pwm(valor)
    st.session_state["pwm_slider"] = ctrl.pwm


def _set_per(valor):
    ctrl.actualizar_per(valor)
    st.session_state["per_slider"] = float(ctrl.per)


st.session_state.setdefault("pwm_slider", int(ctrl.pwm))
st.session_state.setdefault("per_slider", float(ctrl.per))

# --- BARRA LATERAL: CONEXIÓN Y DIMENSIONES DE LA MAQUETA ---
with st.sidebar:
    st.header("Conexión")
    puertos = [p.device for p in serial.tools.list_ports.comports()]
    puerto_sel = st.selectbox("Puerto USB (COM)", puertos if puertos else ["Sin puertos"])
    baud_sel = st.selectbox("Velocidad serial (baudios)", [115200, 9600], index=0)

    c_con1, c_con2 = st.columns(2)
    if c_con1.button("Conectar", icon=":material/usb:", use_container_width=True, type="primary"):
        if puertos:
            ctrl.conectar_serial(puerto_sel, baud_sel)
    if c_con2.button("Salir", icon=":material/link_off:", use_container_width=True):
        ctrl.desconectar()

    if st.button("Modo simulación", icon=":material/science:", use_container_width=True):
        ctrl.iniciar_simulacion()

    if ctrl.running:
        st.success("Simulación activa" if ctrl.sim_mode else f"Conectado: {puerto_sel}")
    else:
        st.warning("Desconectado")

    if ctrl.error_msg:
        st.error(ctrl.error_msg)

    st.divider()
    st.header("Maqueta")
    ctrl.altura_h_cm = st.number_input("Altura de subida H (cm)", 5.0, 50.0, ctrl.altura_h_cm, step=0.5)
    ctrl.largo_rampa_cm = st.number_input("Largo de rampa L (cm)", 5.0, 100.0, ctrl.largo_rampa_cm, step=1.0)
    ctrl.angulo_rampa_deg = st.slider("Inclinación de la rampa (°)", 5.0, 30.0, ctrl.angulo_rampa_deg, step=1.0)

    st.divider()
    if st.button("Borrar registros", icon=":material/delete:", use_container_width=True):
        conn = sqlite3.connect(DB_FILE)
        conn.execute("DELETE FROM lecturas;")
        conn.execute("DELETE FROM canicas;")
        conn.commit()
        conn.close()
        st.toast("Registros de la base de datos borrados.")

# --- PANEL DE CONTROLES EN TIEMPO REAL HACIA EL ARDUINO ---
with st.container():
    panel()
    col_pwm, col_per, col_canica, col_run = st.columns([2.4, 2.2, 1.8, 1.4], gap="large")

    with col_pwm:
        st.markdown("**Velocidad del motor**")
        st.slider(
            "PWM (%)", 10, 100, step=5, key="pwm_slider", label_visibility="collapsed",
            on_change=lambda: ctrl.actualizar_pwm(st.session_state["pwm_slider"]),
        )
        presets_pwm = [("−5", -5, None), ("40%", None, 40), ("60%", None, 60),
                       ("80%", None, 80), ("100%", None, 100), ("+5", 5, None)]
        for col, (txt, delta, absoluto) in zip(st.columns(6), presets_pwm):
            col.button(
                txt, key=f"pwm_{txt}", use_container_width=True,
                on_click=lambda d=delta, a=absoluto: _set_pwm(a if a is not None else ctrl.pwm + d),
            )

    with col_per:
        st.markdown("**Permanencia en el repositorio**")
        st.slider(
            "PER (s)", 0.0, 10.0, step=0.5, key="per_slider", label_visibility="collapsed",
            on_change=lambda: ctrl.actualizar_per(st.session_state["per_slider"]),
        )
        for col, (txt, valor) in zip(st.columns(3), [("0 s", 0.0), ("3 s", 3.0), ("6 s", 6.0)]):
            col.button(txt, key=f"per_{txt}", use_container_width=True,
                       on_click=lambda v=valor: _set_per(v))

    with col_canica:
        st.markdown("**Tipo y peso de canica**")
        preset = st.selectbox(
            "Material",
            ["Chica (Vidrio 5g)", "Grande (Vidrio/Acero 12g)", "Personalizada"],
            label_visibility="collapsed",
        )
        ctrl.tipo_canica = preset
        if preset == "Chica (Vidrio 5g)":
            ctrl.peso_g = 5.0
        elif preset == "Grande (Vidrio/Acero 12g)":
            ctrl.peso_g = 12.0
        ctrl.peso_g = st.number_input("Peso (g)", 1.0, 100.0, ctrl.peso_g, step=0.5)

    with col_run:
        st.markdown("**Marcha del sistema**")
        if st.button("Iniciar", icon=":material/play_arrow:", use_container_width=True, type="primary"):
            ctrl.estado_run = 1
            ctrl.enviar_comando("RUN,1")
        if st.button("Pausar", icon=":material/pause:", use_container_width=True):
            ctrl.estado_run = 0
            ctrl.enviar_comando("RUN,0")
        st.caption("En marcha" if ctrl.estado_run == 1 else "Pausado")


# --- CUERPO PRINCIPAL CON REFRESCO EN TIEMPO REAL ---
@st.fragment(run_every=1)
def render_dashboard():
    conn = sqlite3.connect(DB_FILE, timeout=5.0)
    df_lecturas = pd.read_sql_query("SELECT * FROM lecturas ORDER BY id DESC LIMIT 60", conn)
    df_canicas = pd.read_sql_query("SELECT * FROM canicas ORDER BY id DESC LIMIT 100", conn)
    df_resumen = pd.read_sql_query(
        """
        SELECT
            pwm AS PWM,
            tipo AS Tipo_Canica,
            peso_g AS Peso_g,
            COUNT(*) AS Muestras,
            ROUND(AVG(t_subida), 3) AS T_Subida_Prom_s,
            ROUND(AVG(t_trayecto), 3) AS T_Rampa_Real_s,
            ROUND(AVG(t_rampa_teorico), 3) AS T_Rampa_Teorico_s,
            ROUND(AVG(vel_rampa_ms), 3) AS Vel_Rampa_ms,
            ROUND(AVG(p_elec_w), 3) AS P_Activa_W,
            ROUND(AVG(p_mec_mw), 3) AS P_Mecanica_mW,
            ROUND(AVG(eficiencia_pct), 3) AS Eficiencia_pct
        FROM canicas
        GROUP BY pwm, tipo, peso_g
        ORDER BY pwm ASC, peso_g ASC
        """,
        conn,
    )
    conn.close()

    tab1, tab2, tab3, tab4 = st.tabs(["En vivo", "Física y eficiencia", "Auditoría SQL", "Tablas y CSV"])

    with tab1:
        if not df_lecturas.empty:
            ult = df_lecturas.iloc[0]
            rpm_txt, vueltas_txt = f"{ult['rpm']:.1f}", f"{ult['vueltas']:.2f}"
            canicas_txt = f"{int(ult['canicas'])}"
            p_txt, q_txt = f"{ult['p']:.3f} W", f"{ult['q']:.3f} var"
            s_txt = f"{ult['s']:.3f} VA · FP {ult['fp']:.2f}"
            vi_txt = f"{ult['v']:.2f} V · {ult['i']:.3f} A"
        else:
            rpm_txt, vueltas_txt, canicas_txt = "0.0", "0.00", "0"
            p_txt, q_txt, s_txt, vi_txt = "0.000 W", "0.000 var", "0.000 VA", "0.00 V · 0.000 A"

        if not df_canicas.empty:
            uc = df_canicas.iloc[0]
            pmec_txt = f"{uc['p_mec_mw']:.2f} mW"
            efic_txt = f"{uc['eficiencia_pct']:.2f} %"
            vel_txt = f"{uc['vel_rampa_ms']:.2f} m/s"
            tiempos_txt = f"Subida {uc['t_subida']:.2f} s · Rampa {uc['t_trayecto']:.2f} s"
        else:
            pmec_txt, efic_txt, vel_txt, tiempos_txt = "0.00 mW", "0.00 %", "0.00 m/s", "Sin eventos"

        st.write("")
        k = st.columns(4, gap="medium")
        with k[0]:
            tarjeta_kpi("Velocidad de la noria", f"{rpm_txt} rpm", f"Vueltas: {vueltas_txt}")
        with k[1]:
            tarjeta_kpi("Canicas subidas", canicas_txt, tiempos_txt)
        with k[2]:
            tarjeta_kpi("Potencia activa (P)", p_txt, vi_txt)
        with k[3]:
            tarjeta_kpi("Potencia reactiva (Q)", q_txt, s_txt)

        st.write("")
        k = st.columns(4, gap="medium")
        with k[0]:
            tarjeta_kpi("Potencia mecánica", pmec_txt)
        with k[1]:
            tarjeta_kpi("Eficiencia (Pmec / P)", efic_txt)
        with k[2]:
            tarjeta_kpi("Velocidad en rampa", vel_txt)
        with k[3]:
            tarjeta_kpi("Permanencia configurada", f"{ctrl.per:.1f} s")

        st.write("")
        g1, g2 = st.columns(2, gap="large")
        with g1:
            with st.container():
                panel()
                st.subheader("Potencia activa, reactiva y aparente")
                if not df_lecturas.empty:
                    df_p = df_lecturas.iloc[::-1].copy()
                    df_p["Seg"] = range(1, len(df_p) + 1)
                    df_p = df_p.set_index("Seg")[["p", "q", "s"]].rename(
                        columns={"p": "P activa (W)", "q": "Q reactiva (var)", "s": "S aparente (VA)"}
                    )
                    st.line_chart(df_p, height=270, color=[AZUL, NARANJA, VERDE])
                else:
                    st.info("Esperando tramas DATA desde el Arduino o la simulación.")

        with g2:
            with st.container():
                panel()
                st.subheader("Velocidad del motor y corriente")
                if not df_lecturas.empty:
                    df_r = df_lecturas.iloc[::-1].copy()
                    df_r["Seg"] = range(1, len(df_r) + 1)
                    df_r = df_r.set_index("Seg")[["rpm", "i"]].rename(
                        columns={"rpm": "RPM", "i": "Corriente (A)"}
                    )
                    st.line_chart(df_r, height=270, color=[AZUL, ROJO])
                else:
                    st.info("Sin datos todavía.")

    with tab2:
        seccion("Tiempo teórico y tiempo real", "Rampa sin fricción frente a la medición.")
        if not df_canicas.empty:
            c1, c2 = st.columns(2, gap="large")
            with c1:
                with st.container():
                    panel()
                    df_t = df_canicas.head(20).iloc[::-1].copy()
                    df_t["Canica"] = "#" + df_t["id"].astype(str)
                    df_t = df_t.set_index("Canica")[["t_trayecto", "t_rampa_teorico"]].rename(
                        columns={
                            "t_trayecto": "Real medido S2-S3 (s)",
                            "t_rampa_teorico": "Teórico sin fricción (s)",
                        }
                    )
                    st.line_chart(df_t, height=260, color=[AZUL, GRIS])

            with c2:
                with st.container():
                    panel()
                    st.markdown("**Desglose de tiempos por ciclo**")
                    df_b = df_canicas.head(15).iloc[::-1].copy()
                    df_b["Canica"] = "#" + df_b["id"].astype(str)
                    df_b = df_b.set_index("Canica")[["t_subida", "t_trayecto", "t_permanencia"]].rename(
                        columns={
                            "t_subida": "Subida (s)",
                            "t_trayecto": "Rampa (s)",
                            "t_permanencia": "Permanencia (s)",
                        }
                    )
                    st.bar_chart(df_b, height=260, color=[AZUL, VERDE, NARANJA])

            seccion("Resultados por velocidad y peso", "Promedios agrupados por PWM y tipo de canica.")
            st.dataframe(df_resumen, use_container_width=True, hide_index=True)
        else:
            st.info("Registra al menos una canica para ver la evaluación física y de eficiencia.")

    with tab3:
        seccion("Inserción en tiempo real", "Arduino, Python y SQLite.")
        st.write("**Última trama recibida por el puerto serie**")
        st.code(ctrl.ultima_trama, language="text")

        st.write("**Última sentencia SQL ejecutada para guardar el dato**")
        st.code(ctrl.ultimo_sql_insert, language="sql")

        seccion("Consultas de extracción", "Sentencias SELECT que alimentan las gráficas.")
        st.code(
            """-- Gráficas de potencia eléctrica y RPM en tiempo real:
SELECT * FROM lecturas ORDER BY id DESC LIMIT 60;

-- Tiempos, potencia mecánica y eficiencia por PWM y peso:
SELECT pwm, tipo, peso_g,
       AVG(t_subida) AS t_subida_prom,
       AVG(t_trayecto) AS t_rampa_prom,
       AVG(p_mec_mw) AS p_mec_prom,
       AVG(eficiencia_pct) AS eficiencia_prom
FROM canicas
GROUP BY pwm, tipo, peso_g;""",
            language="sql",
        )

    with tab4:
        seccion("Tabla canicas", "Eventos y cálculos implícitos.")
        st.dataframe(df_canicas, use_container_width=True, hide_index=True)

        seccion("Tabla lecturas", "Telemetría eléctrica cada segundo.")
        st.dataframe(df_lecturas, use_container_width=True, hide_index=True)

        d1, d2 = st.columns(2)
        d1.download_button(
            "Exportar canicas (CSV)", df_canicas.to_csv(index=False).encode("utf-8"),
            "canicas_calculos.csv", "text/csv", icon=":material/download:", use_container_width=True,
        )
        d2.download_button(
            "Exportar lecturas (CSV)", df_lecturas.to_csv(index=False).encode("utf-8"),
            "lecturas_potencia.csv", "text/csv", icon=":material/download:", use_container_width=True,
        )


render_dashboard()

# ---------------------------------------------------------
# 4. CONSULTA HISTÓRICA POR FECHA/HORA Y AGRUPACIÓN TEMPORAL
# ---------------------------------------------------------
seccion("Consulta histórica", "Un momento específico, o agrupada por hora, día, semana o mes.")

modo_historial = st.radio(
    "Tipo de consulta",
    ["Filtrar por fecha y hora exacta", "Agrupar por hora, día, semana o mes"],
    horizontal=True,
    label_visibility="collapsed",
)

conn_hist = sqlite3.connect(DB_FILE, timeout=5.0)

if modo_historial == "Filtrar por fecha y hora exacta":
    f1, f2, f3, f4 = st.columns(4)
    fecha_ini = f1.date_input("Fecha inicio", value=datetime.now().date())
    hora_ini = f2.time_input("Hora inicio", value=dt_time(0, 0))
    fecha_fin = f3.date_input("Fecha fin", value=datetime.now().date())
    hora_fin = f4.time_input("Hora fin", value=dt_time(23, 59))

    ts_inicio = datetime.combine(fecha_ini, hora_ini).timestamp()
    ts_fin = datetime.combine(fecha_fin, hora_fin).timestamp()

    df_hist_lecturas = pd.read_sql_query(
        """
        SELECT fecha_hora, rpm, vueltas, canicas, pwm, v, i, p, s, q
        FROM lecturas
        WHERE ts BETWEEN ? AND ?
        ORDER BY ts ASC
        """,
        conn_hist,
        params=(ts_inicio, ts_fin),
    )

    df_hist_canicas = pd.read_sql_query(
        """
        SELECT fecha_hora, num, t_subida, t_trayecto, t_permanencia,
               pwm, per, tipo, peso_g, p_mec_mw, eficiencia_pct
        FROM canicas
        WHERE ts BETWEEN ? AND ?
        ORDER BY ts ASC
        """,
        conn_hist,
        params=(ts_inicio, ts_fin),
    )

    st.caption(
        f"Registros en ese intervalo: {len(df_hist_lecturas)} lecturas eléctricas y {len(df_hist_canicas)} canicas"
    )

    if not df_hist_lecturas.empty:
        h1, h2 = st.columns(2, gap="large")
        with h1:
            with st.container():
                panel()
                st.subheader("Potencia activa y reactiva")
                st.line_chart(df_hist_lecturas.set_index("fecha_hora")[["p", "q"]], height=260, color=[AZUL, NARANJA])
        with h2:
            with st.container():
                panel()
                st.subheader("Velocidad (RPM)")
                st.line_chart(df_hist_lecturas.set_index("fecha_hora")[["rpm"]], height=260, color=AZUL)

        st.dataframe(df_hist_canicas, use_container_width=True, hide_index=True)
    else:
        st.info("No hay datos guardados en ese rango de fecha y hora.")

else:
    granularidad = st.selectbox(
        "Agrupar estadísticas por",
        ["Por hora", "Por día", "Por semana", "Por mes"],
        index=2,
    )

    formatos_sql = {
        "Por hora": "%Y-%m-%d %H:00",
        "Por día": "%Y-%m-%d",
        "Por semana": "%Y-Sem %W",
        "Por mes": "%Y-%m",
    }
    fmt = formatos_sql[granularidad]

    df_agrupado = pd.read_sql_query(
        f"""
        SELECT strftime('{fmt}', ts, 'unixepoch', 'localtime') AS periodo,
               COUNT(*) AS canicas_procesadas,
               ROUND(AVG(t_subida), 3) AS t_subida_prom_s,
               ROUND(AVG(t_trayecto), 3) AS t_rampa_prom_s,
               ROUND(AVG(t_permanencia), 3) AS permanencia_prom_s,
               ROUND(AVG(p_elec_w), 3) AS p_activa_prom_w,
               ROUND(AVG(p_mec_mw), 3) AS p_mecanica_prom_mw,
               ROUND(AVG(eficiencia_pct), 3) AS eficiencia_prom_pct
        FROM canicas
        GROUP BY periodo
        ORDER BY periodo ASC
        """,
        conn_hist,
    )

    if not df_agrupado.empty:
        a1, a2 = st.columns(2, gap="large")
        with a1:
            with st.container():
                panel()
                st.subheader(f"Canicas procesadas ({granularidad.lower()})")
                st.bar_chart(df_agrupado.set_index("periodo")[["canicas_procesadas"]], height=260, color=AZUL)
        with a2:
            with st.container():
                panel()
                st.subheader(f"Eficiencia y potencia mecánica ({granularidad.lower()})")
                st.line_chart(
                    df_agrupado.set_index("periodo")[["eficiencia_prom_pct", "p_mecanica_prom_mw"]],
                    height=260, color=[VERDE, AZUL],
                )

        st.dataframe(df_agrupado, use_container_width=True, hide_index=True)
    else:
        st.info("Aún no hay suficientes registros en la tabla canicas para agrupar por periodo.")

conn_hist.close()

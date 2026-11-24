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

DB_FILE = "maqueta_canicas.db"
GRAVEDAD = 9.81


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
# 3. INTERFAZ GRÁFICA Y PANEL DE CONTROL (Streamlit)
# ---------------------------------------------------------
st.set_page_config(page_title="Maqueta de Canicas · Control y BD", layout="wide")
ctrl = get_controller()

st.title("Elevador de Canicas · Control, Cálculos Físicos y Base de Datos")

# --- BARRA LATERAL: CONEXIÓN Y DIMENSIONES DE LA MAQUETA ---
with st.sidebar:
    st.header("1. Conexión Arduino")
    puertos = [p.device for p in serial.tools.list_ports.comports()]
    puerto_sel = st.selectbox("Puerto USB (COM)", puertos if puertos else ["Sin puertos"])
    baud_sel = st.selectbox("Baudrate", [115200, 9600], index=0)

    c_con1, c_con2 = st.columns(2)
    if c_con1.button("Conectar", use_container_width=True, type="primary"):
        if puertos:
            ctrl.conectar_serial(puerto_sel, baud_sel)
    if c_con2.button("Desconectar", use_container_width=True):
        ctrl.desconectar()

    if st.button("Modo Simulación (Pruebas)", use_container_width=True):
        ctrl.iniciar_simulacion()

    if ctrl.running:
        st.success("Simulación activa" if ctrl.sim_mode else f"Conectado: {puerto_sel}")
    else:
        st.warning("Desconectado")

    if ctrl.error_msg:
        st.error(ctrl.error_msg)

    st.divider()
    st.header("2. Parámetros Físicos")
    ctrl.altura_h_cm = st.number_input("Altura de subida H (cm)", 5.0, 50.0, ctrl.altura_h_cm, step=0.5)
    ctrl.largo_rampa_cm = st.number_input("Largo de rampa L (cm)", 5.0, 100.0, ctrl.largo_rampa_cm, step=1.0)
    ctrl.angulo_rampa_deg = st.slider("Inclinación rampa (°)", 5.0, 30.0, ctrl.angulo_rampa_deg, step=1.0)

    st.divider()
    if st.button("Reiniciar Tablas BD", use_container_width=True):
        conn = sqlite3.connect(DB_FILE)
        conn.execute("DELETE FROM lecturas;")
        conn.execute("DELETE FROM canicas;")
        conn.commit()
        conn.close()
        st.toast("Registros de la base de datos borrados.")

# --- PANEL SUPERIOR: CONTROLES EN TIEMPO REAL HACIA EL ARDUINO ---
with st.container(border=True):
    col_pwm, col_per, col_canica, col_run = st.columns([2.4, 2.2, 1.8, 1.4])

    with col_pwm:
        st.markdown("**Velocidad del motor (PWM %)**")
        pwm_slider = st.slider(
            "PWM Slider", 10, 100, ctrl.pwm, step=5, label_visibility="collapsed"
        )
        if pwm_slider != ctrl.pwm:
            ctrl.actualizar_pwm(pwm_slider)

        b_dec, b_40, b_60, b_80, b_100, b_inc = st.columns(6)
        if b_dec.button("-5%", use_container_width=True):
            ctrl.actualizar_pwm(ctrl.pwm - 5)
            st.rerun()
        if b_40.button("40%", use_container_width=True):
            ctrl.actualizar_pwm(40)
            st.rerun()
        if b_60.button("60%", use_container_width=True):
            ctrl.actualizar_pwm(60)
            st.rerun()
        if b_80.button("80%", use_container_width=True):
            ctrl.actualizar_pwm(80)
            st.rerun()
        if b_100.button("100%", use_container_width=True):
            ctrl.actualizar_pwm(100)
            st.rerun()
        if b_inc.button("+5%", use_container_width=True):
            ctrl.actualizar_pwm(ctrl.pwm + 5)
            st.rerun()

    with col_per:
        st.markdown("**Permanencia en repositorio (s)**")
        per_slider = st.slider(
            "PER Slider", 0.0, 10.0, ctrl.per, step=0.5, label_visibility="collapsed"
        )
        if per_slider != ctrl.per:
            ctrl.actualizar_per(per_slider)

        p0, p3, p6 = st.columns(3)
        if p0.button("0 s (Paso directo)", use_container_width=True):
            ctrl.actualizar_per(0.0)
            st.rerun()
        if p3.button("3 s", use_container_width=True):
            ctrl.actualizar_per(3.0)
            st.rerun()
        if p6.button("6 s", use_container_width=True):
            ctrl.actualizar_per(6.0)
            st.rerun()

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
        r1, r2 = st.columns(2)
        if r1.button("Iniciar", use_container_width=True, type="primary"):
            ctrl.estado_run = 1
            ctrl.enviar_comando("RUN,1")
        if r2.button("Pausar", use_container_width=True):
            ctrl.estado_run = 0
            ctrl.enviar_comando("RUN,0")
        st.caption(f"Estado: {'EN MARCHA' if ctrl.estado_run == 1 else 'PAUSADO'}")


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

    tab1, tab2, tab3, tab4 = st.tabs([
        "1. Telemetría y Gráficas en Vivo",
        "2. Cálculos Físicos y Eficiencia",
        "3. Auditoría SQL (Inserción y Extracción)",
        "4. Tablas de Base de Datos y CSV",
    ])

    with tab1:
        if not df_lecturas.empty:
            ult = df_lecturas.iloc[0]
            rpm_txt = f"{ult['rpm']:.1f}"
            vueltas_txt = f"{ult['vueltas']:.2f}"
            canicas_txt = f"{int(ult['canicas'])}"
            p_txt = f"{ult['p']:.3f} W"
            q_txt = f"{ult['q']:.3f} var"
            s_txt = f"{ult['s']:.3f} VA (FP: {ult['fp']:.2f})"
            vi_txt = f"{ult['v']:.2f} V | {ult['i']:.3f} A"
        else:
            rpm_txt, vueltas_txt, canicas_txt = "0.0", "0.00", "0"
            p_txt, q_txt, s_txt, vi_txt = "0.000 W", "0.000 var", "0.000 VA", "0.00 V | 0.000 A"

        if not df_canicas.empty:
            uc = df_canicas.iloc[0]
            pmec_txt = f"{uc['p_mec_mw']:.2f} mW"
            efic_txt = f"{uc['eficiencia_pct']:.2f} %"
            vel_txt = f"{uc['vel_rampa_ms']:.2f} m/s"
            tiempos_txt = f"Sub: {uc['t_subida']:.2f}s | Rampa: {uc['t_trayecto']:.2f}s"
        else:
            pmec_txt, efic_txt, vel_txt, tiempos_txt = "0.00 mW", "0.00 %", "0.00 m/s", "Sin eventos"

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("RPM Noria", rpm_txt, delta=f"Vueltas: {vueltas_txt}", delta_color="off")
        k2.metric("Canicas Subidas", canicas_txt, delta=tiempos_txt, delta_color="off")
        k3.metric("Potencia Activa (P)", p_txt, delta=vi_txt, delta_color="off")
        k4.metric("Potencia Reactiva (Q)", q_txt, delta=s_txt, delta_color="off")

        k5, k6, k7, k8 = st.columns(4)
        k5.metric("Potencia Mecánica (Pmec)", pmec_txt)
        k6.metric("Eficiencia (η = Pmec/P)", efic_txt)
        k7.metric("Velocidad en Rampa", vel_txt)
        k8.metric("Permanencia Configurada", f"{ctrl.per:.1f} s")

        g1, g2 = st.columns(2)
        with g1:
            st.subheader("Potencia Activa (P), Reactiva (Q) y Aparente (S)")
            if not df_lecturas.empty:
                df_p = df_lecturas.iloc[::-1].copy()
                df_p["Seg"] = range(1, len(df_p) + 1)
                df_p = df_p.set_index("Seg")[["p", "q", "s"]].rename(
                    columns={"p": "P Activa (W)", "q": "Q Reactiva (var)", "s": "S Aparente (VA)"}
                )
                st.line_chart(df_p, height=270)
            else:
                st.info("Esperando tramas DATA desde Arduino o Simulación...")

        with g2:
            st.subheader("Velocidad del Motor (RPM) y Corriente (A)")
            if not df_lecturas.empty:
                df_r = df_lecturas.iloc[::-1].copy()
                df_r["Seg"] = range(1, len(df_r) + 1)
                df_r = df_r.set_index("Seg")[["rpm", "i"]].rename(
                    columns={"rpm": "RPM", "i": "Corriente (A)"}
                )
                st.line_chart(df_r, height=270)
            else:
                st.info("Sin datos todavía.")

    with tab2:
        st.subheader("Evaluación Física: Tiempo Teórico vs. Tiempo Real en Rampa")
        if not df_canicas.empty:
            c_graf1, c_graf2 = st.columns(2)
            with c_graf1:
                df_t = df_canicas.head(20).iloc[::-1].copy()
                df_t["Canica"] = "#" + df_t["id"].astype(str)
                df_t = df_t.set_index("Canica")[["t_trayecto", "t_rampa_teorico"]].rename(
                    columns={
                        "t_trayecto": "Tiempo Real Medido S2-S3 (s)",
                        "t_rampa_teorico": "Tiempo Teórico sin Fricción (s)",
                    }
                )
                st.line_chart(df_t, height=260)

            with c_graf2:
                st.markdown("**Desglose de Tiempos por Ciclo (Subida, Rampa y Permanencia)**")
                df_b = df_canicas.head(15).iloc[::-1].copy()
                df_b["Canica"] = "#" + df_b["id"].astype(str)
                df_b = df_b.set_index("Canica")[["t_subida", "t_trayecto", "t_permanencia"]].rename(
                    columns={
                        "t_subida": "Subida (s)",
                        "t_trayecto": "Trayecto Rampa (s)",
                        "t_permanencia": "Permanencia Repositorio (s)",
                    }
                )
                st.bar_chart(df_b, height=260)

            st.subheader("Resultados Agrupados por Velocidad (PWM) y Peso de Canica")
            st.dataframe(df_resumen, use_container_width=True, hide_index=True)
        else:
            st.info("Registra al menos una canica para visualizar la evaluación física y de eficiencia.")

    with tab3:
        st.markdown("### 1. Flujo de Inserción en Tiempo Real (`Arduino → Python → SQLite`)")
        st.write("**Última trama recibida por puerto serie:**")
        st.code(ctrl.ultima_trama, language="text")

        st.write("**Última sentencia SQL ejecutada automáticamente para depositar el dato:**")
        st.code(ctrl.ultimo_sql_insert, language="sql")

        st.divider()
        st.markdown("### 2. Sentencias de Extracción (`SELECT`) usadas para las gráficas")
        st.code(
            """-- Extracción para gráficas de potencia eléctrica y RPM en tiempo real:
SELECT * FROM lecturas ORDER BY id DESC LIMIT 60;

-- Extracción agrupada para evaluar tiempos, potencia mecánica y eficiencia por PWM y peso:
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
        st.subheader("Tabla `canicas` (Eventos y Cálculos Implícitos)")
        st.dataframe(df_canicas, use_container_width=True, hide_index=True)

        st.subheader("Tabla `lecturas` (Telemetría Eléctrica cada 1 segundo)")
        st.dataframe(df_lecturas, use_container_width=True, hide_index=True)

        d1, d2 = st.columns(2)
        d1.download_button(
            "Exportar `canicas` a CSV",
            df_canicas.to_csv(index=False).encode("utf-8"),
            "canicas_calculos.csv",
            "text/csv",
            use_container_width=True,
        )
        d2.download_button(
            "Exportar `lecturas` a CSV",
            df_lecturas.to_csv(index=False).encode("utf-8"),
            "lecturas_potencia.csv",
            "text/csv",
            use_container_width=True,
        )


render_dashboard()

# ---------------------------------------------------------
# 4. CONSULTA HISTÓRICA POR FECHA/HORA Y AGRUPACIÓN TEMPORAL
# ---------------------------------------------------------
st.divider()
st.header("Consulta Histórica (Momento Específico, Semanas y Meses)")

modo_historial = st.radio(
    "Tipo de consulta histórica:",
    ["Filtrar por fecha y hora exacta", "Agrupar historial por Hora / Día / Semana / Mes"],
    horizontal=True,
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
        f"Registros encontrados en ese intervalo: {len(df_hist_lecturas)} lecturas eléctricas | {len(df_hist_canicas)} canicas"
    )

    if not df_hist_lecturas.empty:
        g_h1, g_h2 = st.columns(2)
        with g_h1:
            st.subheader("Histórico de Potencia Activa (P) y Reactiva (Q)")
            st.line_chart(df_hist_lecturas.set_index("fecha_hora")[["p", "q"]], height=260)
        with g_h2:
            st.subheader("Histórico de RPM")
            st.line_chart(df_hist_lecturas.set_index("fecha_hora")[["rpm"]], height=260)

        st.dataframe(df_hist_canicas, use_container_width=True, hide_index=True)
    else:
        st.info("No hay datos guardados dentro de ese rango de fecha y hora.")

else:
    granularidad = st.selectbox(
        "Agrupar estadísticas por:",
        ["Por Hora", "Por Día", "Por Semana", "Por Mes"],
        index=2,
    )

    formatos_sql = {
        "Por Hora": "%Y-%m-%d %H:00",
        "Por Día": "%Y-%m-%d",
        "Por Semana": "%Y-Sem %W",
        "Por Mes": "%Y-%m",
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
        c_ag1, c_ag2 = st.columns(2)
        with c_ag1:
            st.subheader(f"Canicas Procesadas ({granularidad})")
            st.bar_chart(df_agrupado.set_index("periodo")[["canicas_procesadas"]], height=260)
        with c_ag2:
            st.subheader(f"Eficiencia (%) y Potencia Mecánica ({granularidad})")
            st.line_chart(
                df_agrupado.set_index("periodo")[["eficiencia_prom_pct", "p_mecanica_prom_mw"]],
                height=260,
            )

        st.dataframe(df_agrupado, use_container_width=True, hide_index=True)
    else:
        st.info("Aún no hay suficientes registros en la tabla `canicas` para agrupar por periodo.")

conn_hist.close()
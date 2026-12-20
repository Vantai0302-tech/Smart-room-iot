"""N06 Smart Room Control Center — pastel MQTT dashboard with a rotatable 3D room.

Place this file at gateway/src/n06_dashboard.py beside n06_event_store.py.
Run from the repository root:
    python -m streamlit run gateway/src/n06_dashboard.py --server.port 8505

Requires: streamlit, plotly, paho-mqtt, pandas.
The visualized state is reported by Node B; MQTT PUBACK is not actuator feedback.
"""
from __future__ import annotations

import html
import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import paho.mqtt.client as mqtt
import streamlit as st

from n06_event_store import EventRecorder

DB_PATH = Path(os.environ.get("N06_DB_PATH", Path(__file__).with_name("n06_events.db"))).resolve()
MQTT_HOST = os.environ.get("N06_MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.environ.get("N06_MQTT_PORT", "1883"))
CMD_TOPIC = "smartroom/nodeB/cmd"
T_TELEMETRY = "smartroom/nodeA/telemetry"
T_STATUS = "smartroom/nodeB/status"
T_STATE = "smartroom/nodeB/state"
T_ACK = "smartroom/nodeB/ack"

st.set_page_config(
    page_title="Smart Room Control Center | N06",
    page_icon="🏠", layout="wide", initial_sidebar_state="expanded"
)

STYLE = r"""
<style>
:root {color-scheme:light;--ink:#22335e;--blue:#407ff5;--pink:#f75a99;--white:#fff;--line:#e2e9fa;}
html,body,.stApp,[data-testid="stAppViewContainer"]{background:#f8fbff!important;color:#22335e!important}
[data-testid="stAppViewContainer"]{background:radial-gradient(circle at 93% 5%,#fff3f9 0,transparent 33%),radial-gradient(circle at 8% 3%,#edf4ff 0,transparent 35%),#f9fbff!important}
[data-testid="stHeader"]{background:transparent!important}
[data-testid="stSidebar"]{background:linear-gradient(154deg,#e7efff 0%,#eef3ff 69%,#f9e7f1 100%)!important;border-right:1px solid #dce6fa!important}
[data-testid="stSidebar"] [data-testid="stVerticalBlock"]{gap:.9rem!important}
[data-testid="stSidebar"] .stForm{background:transparent!important;border:0!important;padding:0!important}
.block-container{max-width:1740px!important;padding:1.25rem 1.45rem 1.8rem!important}
[data-testid="stSidebar"] .block-container{padding-top:1rem!important}
h1,h2,h3,p,label{color:#253660!important}
.stButton>button,[data-testid="stFormSubmitButton"] button{border-radius:14px!important;font-weight:800!important;border:1px solid #dbe6fc!important;min-height:45px!important;transition:all .18s ease!important}
.stButton>button:hover:not(:disabled){box-shadow:0 8px 20px #5682d02c!important;transform:translateY(-1px)}
.stButton>button:disabled{opacity:.46!important}
[data-testid="stFormSubmitButton"] button{background:linear-gradient(100deg,#fb76b3,#f44f91)!important;color:#fff!important;border:0!important;box-shadow:0 8px 19px #ef69a43b!important}
[data-testid="stFormSubmitButton"] button p{color:white!important;font-size:1rem!important}
.st-key-fan_on button{background:#4c88f8!important;color:white!important;border:0!important}
.st-key-light_on button{background:#fb639e!important;color:white!important;border:0!important}
.st-key-fan_off button,.st-key-light_off button{background:#f1f4fb!important;color:#5b6f9c!important}
.st-key-fan_auto button,.st-key-light_auto button{background:#e5f6ef!important;color:#167f66!important;border-color:#c8eadc!important}
[data-testid="stVerticalBlockBorderWrapper"]>div{border-radius:24px!important;background:white!important;border-color:#e5eafb!important;box-shadow:0 9px 24px #556d9720!important}
[data-testid="stExpander"]{border:1px solid #e5eafb!important;border-radius:15px!important;background:#fff!important}
[data-testid="stDataFrame"]{border-radius:12px!important;overflow:hidden}
div[data-baseweb="input"]>div{border-radius:15px!important;background:#fff!important;border:1px solid #cfdcff!important}
.topbar{display:flex;align-items:center;justify-content:space-between;gap:18px;flex-wrap:wrap;margin:4px 0 18px}
.brand{font-weight:850;letter-spacing:-1px;color:#263d82;font-size:2.1rem;line-height:1.14}
.brand span{color:#f35b97}
.top-icons{font-size:1.45rem;color:#7a90bf;letter-spacing:11px}
.sidebar-mark{height:105px;display:flex;align-items:center;justify-content:center;font-size:4.3rem;margin:14px 0 8px;border-radius:30px;background:radial-gradient(circle,#d2e5ff 20%,transparent 55%)}
.sidebar-heading{font-weight:820;font-size:1.5rem;color:#263d82;margin:0 0 12px}
.status-row{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:25px}
.status-pill{border-radius:999px;background:#e4f8ed;color:#198050;display:inline-flex;gap:7px;align-items:center;padding:9px 15px;font-weight:750;font-size:.84rem}
.status-pill.warn{background:#ffebf3;color:#c94278}
.status-pill.idle{background:#edf2ff;color:#5374c4}
.metrics-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:13px;margin:0 0 25px}
.metric-tile{position:relative;overflow:hidden;min-height:130px;padding:20px 14px 20px;border-radius:24px;box-shadow:0 5px 18px #7c8fa316;border:1px solid #ffffffb5}
.metric-tile:after{content:"";position:absolute;left:-12%;bottom:-57px;width:130%;height:100px;border-radius:48% 60% 0 0;transform:rotate(-4deg);opacity:.46}
.metric-tile .tile-top{position:relative;z-index:1;display:flex;align-items:center;gap:7px;color:#3d4767;font-size:.9rem;font-weight:720;white-space:nowrap}
.metric-tile .tile-icon{font-size:1.65rem;line-height:1}
.metric-tile .tile-value{position:relative;z-index:1;margin-top:14px;font-size:1.38rem;line-height:1.18;font-weight:850;color:#223868;overflow-wrap:anywhere}
.tile-temp{background:#ffeff5}.tile-temp:after{background:#fab7d1}
.tile-humidity{background:#ecf5ff}.tile-humidity:after{background:#9acbff}
.tile-lux{background:#fff6e7}.tile-lux:after{background:#ffe0a3}
.tile-door{background:#f1edff}.tile-door:after{background:#cfb9ff}
.tile-fan{background:#eaf2ff}.tile-fan:after{background:#afcfff}
.tile-light{background:#ffedf5}.tile-light:after{background:#ffb8d3}
.section-heading{font-size:1.13rem;font-weight:850;color:#233969;margin:0 0 16px}
.control-title{font-size:1rem;font-weight:800;margin:8px 0 6px;color:#344779}
.device-result{font-size:.87rem;color:#677aab;font-weight:650;margin:8px 0 14px}
.device-result.on{color:#247ab8}
.device-result.off{color:#8393b3}
.event-row{border-bottom:1px solid #e8edfa;padding:10px 0;font-size:.86rem}
.event-row:last-child{border-bottom:0}
.event-name{font-weight:730;color:#2f4277}
.event-date{float:right;color:#91a1bb;font-size:.75rem}
.summary-strip{border-radius:16px;padding:12px 14px;margin:13px 0;background:#e7f8ef;color:#198051;font-size:.89rem;font-weight:720}
.summary-strip.warn{background:#fff0f4;color:#bd447a}
.room-tip{color:#8292b2;font-size:.82rem;text-align:center;margin-top:-6px}
div[data-testid="stPlotlyChart"]{background:linear-gradient(180deg,#f9fbff,#fff);border-radius:15px}
@media (max-width:1320px){.metrics-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.brand{font-size:1.65rem}}
@media (max-width:750px){.metrics-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.block-container{padding:1rem!important}.brand{font-size:1.45rem}.metric-tile{min-height:112px}}
</style>
"""
st.markdown(STYLE, unsafe_allow_html=True)


def escape(v) -> str:
    return html.escape(str(v), quote=True)


def fetch_events(limit=400) -> pd.DataFrame:
    if not DB_PATH.is_file():
        return pd.DataFrame()
    try:
        with sqlite3.connect(str(DB_PATH), timeout=4) as conn:
            return pd.read_sql_query("SELECT * FROM events ORDER BY id DESC LIMIT ?", conn, params=(limit,))
    except (sqlite3.Error, pd.errors.DatabaseError, OSError):
        return pd.DataFrame()


@st.cache_resource(show_spinner=False)
def recorder():
    return EventRecorder(db_path=DB_PATH)


class LiveMQTT:
    """One MQTT client per user session; callbacks update data but never render Streamlit widgets."""
    def __init__(self, username: str, password: str):
        self.lock = threading.RLock()
        self.data = {"connected":False,"error":"", "status":None,
                     "telemetry":{},"state":{},"last_ack":{},"last_at":{}}
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id="n06-dashboard-"+uuid.uuid4().hex[:10])
        self.client.username_pw_set(username, password)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.connect(MQTT_HOST, MQTT_PORT, keepalive=40)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        ok = reason_code == 0
        with self.lock:
            self.data["connected"] = ok
            self.data["error"] = "" if ok else str(reason_code)
        if ok:
            for topic in (T_TELEMETRY,T_STATUS,T_STATE,T_ACK):
                client.subscribe(topic, qos=1)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        with self.lock:
            self.data["connected"] = False
            self.data["status"] = None
            self.data["error"] = str(reason_code)

    def _on_message(self, client, userdata, msg):
        now = time.time()
        if msg.topic == T_STATUS:
            with self.lock:
                self.data["status"] = msg.payload.decode("utf-8", errors="replace").strip()
                self.data["last_at"]["status"] = now
                if self.data["status"] != "online":
                    self.data["state"] = {}
            return
        if msg.topic not in (T_TELEMETRY,T_STATE,T_ACK):
            return
        try:
            d = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeError):
            return
        if not isinstance(d, dict):
            return
        with self.lock:
            if msg.topic == T_TELEMETRY:
                if d.get("sensor_valid") is True:
                    self.data["telemetry"] = d
                    self.data["last_at"]["telemetry"] = now
            elif msg.topic == T_STATE:
                self.data["state"] = d
                self.data["last_at"]["state"] = now
            elif msg.topic == T_ACK:
                self.data["last_ack"] = d
                self.data["last_at"]["last_ack"] = now
                # Some mocks publish ACK only, not a separate state message.
                if isinstance(d.get("actual_state"), dict):
                    self.data["state"] = d
                    self.data["last_at"]["state"] = now

    def snapshot(self) -> dict:
        with self.lock:
            return {k:(v.copy() if isinstance(v,dict) else v) for k,v in self.data.items()}

    def publish(self, target: str, value: bool | None) -> str:
        """Publish ON/OFF, or RELEASE (value=None) to return control to AUTO."""
        if target not in ("fan", "light") or (
            value is not None and type(value) is not bool
        ):
            raise ValueError("Lệnh điều khiển không hợp lệ")
        snap = self.snapshot()
        if not snap["connected"] or snap["status"] != "online":
            raise ConnectionError("MQTT hoặc Node B chưa online")
        now = int(time.time()*1000)
        cid = "ui-"+uuid.uuid4().hex[:12]
        action = "RELEASE" if value is None else "ON" if value else "OFF"
        d = {
            "command_id": cid,
            "target": target,
            "action": action,
            "source": "cloud",
            "duration_ms": 0,
            "issued_at_ms": now,
            "expires_at_ms": now + 10000,
            "policy_version": 1,
        }
        inf = self.client.publish(CMD_TOPIC,json.dumps(d,separators=(",",":")),qos=1,retain=False)
        if inf.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(f"MQTT publish error {inf.rc}")
        inf.wait_for_publish(timeout=2)
        if not inf.is_published():
            raise TimeoutError("Broker chưa xác nhận publish")
        return cid

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


def status_pill(label: str, good: bool, muted=False) -> str:
    cls = "idle" if muted else "" if good else "warn"
    dot = "✓" if good else "●"
    return f'<span class="status-pill {cls}">{dot} {escape(label)}</span>'


def metric_card(title, value, icon, css):
    return (f'<div class="metric-tile tile-{css}">'
            f'<div class="tile-top"><span class="tile-icon">{escape(icon)}</span>{escape(title)}</div>'
            f'<div class="tile-value">{escape(value)}</div></div>')


def fmt(x, unit="", decimals=0):
    if not isinstance(x,(float,int)) or isinstance(x,bool):
        return "—"
    return f"{x:.{decimals}f}{unit}"


def format_state(v):
    return "Đang bật" if v is True else "Đang tắt" if v is False else "—"


def vn_time(value: str) -> str:
    try:
        d = datetime.fromisoformat(value.replace("Z","+00:00"))
        return d.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%d/%m %H:%M")
    except (ValueError, TypeError, AttributeError):
        return ""


# --- 3D room model: interactive Plotly with persistent camera ---
def draw_room_3d(*, fan, light, door, temp, humidity, lux, online, mode, live_state):
    """Illustrative model; device coordinates are schematic, not physical survey data."""
    fig = go.Figure()

    def cuboid(x0, y0, z0, x1, y1, z1, color, name, opacity=1.0, border=None):
        vertices = [(x0,y0,z0),(x1,y0,z0),(x1,y1,z0),(x0,y1,z0),
                    (x0,y0,z1),(x1,y0,z1),(x1,y1,z1),(x0,y1,z1)]
        # 12 triangles for a closed cuboid
        faces = [(0,1,2),(0,2,3),(4,6,5),(4,7,6),
                 (0,4,5),(0,5,1),(1,5,6),(1,6,2),
                 (2,6,7),(2,7,3),(3,7,4),(3,4,0)]
        fig.add_trace(go.Mesh3d(
            x=[v[0] for v in vertices], y=[v[1] for v in vertices], z=[v[2] for v in vertices],
            i=[t[0] for t in faces], j=[t[1] for t in faces], k=[t[2] for t in faces],
            color=color, opacity=opacity, flatshading=True, name=name,
            hovertemplate=f"{name}<extra></extra>", showlegend=False,
            lighting=dict(ambient=.78, diffuse=.7, roughness=.95, specular=.1)
        ))
        if border:
            wire = [(0,1),(1,2),(2,3),(3,0),(4,5),(5,6),(6,7),(7,4),(0,4),(1,5),(2,6),(3,7)]
            xx,yy,zz=[],[],[]
            for a,b in wire:
                xx.extend((vertices[a][0], vertices[b][0], None))
                yy.extend((vertices[a][1], vertices[b][1], None))
                zz.extend((vertices[a][2], vertices[b][2], None))
            fig.add_trace(go.Scatter3d(x=xx,y=yy,z=zz,mode='lines',line=dict(color=border,width=2),
                           hoverinfo='skip',showlegend=False))

    def line(a,b,color='#96a5bd',width=5):
        fig.add_trace(go.Scatter3d(x=[a[0],b[0]],y=[a[1],b[1]],z=[a[2],b[2]],
            mode='lines',line=dict(color=color,width=width),hoverinfo='skip',showlegend=False))

    def marker(x,y,z,text,color,symbol='circle',size=8):
        fig.add_trace(go.Scatter3d(x=[x],y=[y],z=[z],mode='markers+text',
            marker=dict(size=size,color=color,symbol=symbol,line=dict(color='#ffffff',width=2)),
            text=[text],textposition='top center',textfont=dict(color='#344E87',size=11),
            name=text,hovertemplate=text+'<extra></extra>',showlegend=False))

    # 8m x 6m room (perspective front left), low transparent rear / side walls
    cuboid(0,0,-.15,8,6,0,'#E9EFFA','Sàn phòng',1.0)
    cuboid(0,0,0,.10,6,3.2,'#D2E1FF','Tường trái',.17)
    cuboid(0,5.9,0,8,6,3.2,'#DBE8FF','Tường sau',.19)
    cuboid(7.9,0,0,8,6,3.2,'#DBE8FF','Tường phải',.14)
    for x in range(1,8): line((x,0,.014),(x,6,.014),'#D0DEF5',1.4)
    for y in range(1,6): line((0,y,.014),(8,y,.014),'#D0DEF5',1.4)
    # back window (semi-transparent pane)
    cuboid(1.0,5.79,1.35,3.15,5.84,2.6,'#B3D7FF','Cửa sổ',.48,'#90B8EE')
    line((2.07,5.77,1.35),(2.07,5.77,2.6),'#89ADE5',4)
    # rug + sofa + couch cushions
    cuboid(2.7,2.05,.025,6.0,4.45,.055,'#EDE8FB','Thảm phòng')
    cuboid(4.3,4.55,.05,7.35,5.60,.75,'#8EADFA','Ghế sofa')
    cuboid(4.3,5.35,.55,7.35,5.60,1.18,'#7598EB','Tựa sofa')
    cuboid(4.23,4.55,.25,4.5,5.6,1.02,'#87A9F4','Tay ghế trái')
    cuboid(7.14,4.55,.25,7.42,5.6,1.02,'#87A9F4','Tay ghế phải')
    # work desk + monitor
    cuboid(.55,1.7,.78,3.0,2.75,.92,'#D9BDA8','Bàn học')
    for x in (.72,2.79):
        for y in (1.85,2.52): cuboid(x,y,0,x+.1,y+.1,.79,'#C5A693','Chân bàn')
    cuboid(1.45,2.27,.92,2.2,2.37,1.55,'#536A9F','Màn hình máy tính')
    cuboid(1.51,2.24,1.01,2.14,2.25,1.48,'#BCE6FE','Màn hình hiển thị')
    # ceiling light, show luminosity based on actual device state
    light_color = '#F75A94' if light is True else '#ACC1E9'
    line((4.15,3.1,3.2),(4.15,3.1,2.8),'#98ABD1',6)
    cuboid(3.72,2.66,2.73,4.58,3.51,2.83,light_color,'Đèn trần '+('ON' if light else 'OFF' if light is False else 'UNKNOWN'),.95)
    if light is True: cuboid(3.48,2.42,2.63,4.82,3.75,2.70,'#FFC5DE','Ánh đèn',.35)
    # ceiling fan with center + four flat blades
    fan_color = '#5485F6' if fan is True else '#A5B6D4'
    line((2.2,4.15,3.2),(2.2,4.15,2.85),'#819CCF',5)
    cuboid(2.03,3.98,2.78,2.37,4.32,2.92,fan_color,'Động cơ quạt')
    for dx0,dy0,dx1,dy1 in [(-1.05,-.13,-.22,.13),(.22,-.13,1.05,.13),(-.13,-1.05,.13,-.22),(-.13,.22,.13,1.05)]:
        cuboid(2.2+dx0,4.15+dy0,2.8,2.2+dx1,4.15+dy1,2.84,fan_color,'Cánh quạt')
    # right wall door (indicative)
    door_color = '#79CDBF' if door is True else '#DAB89E' if door is False else '#B4C1D5'
    cuboid(7.73,.55,0,7.83,1.75,2.25,door_color,'Cửa '+('OPEN' if door is True else 'CLOSED' if door is False else 'UNKNOWN'),.83)
    marker(7.55,1.55,1.05,'🚪 Cửa: '+('MỞ' if door is True else 'ĐÓNG' if door is False else '--'),'#C49A86')
    # sensors / controller block
    cuboid(.72,2.42,.93,1.05,2.79,1.12,'#ffffff','Cảm biến',1,'#A8BBE2')
    cuboid(6.85,.45,.05,7.35,.98,.25,'#5485F6','ESP32-S3 Node B')
    ttxt=f'{temp:.1f} °C' if isinstance(temp,(int,float)) else '--'
    htxt=f'{humidity:.0f}%' if isinstance(humidity,(int,float)) else '--'
    ltxt=f'{lux:g} lux' if isinstance(lux,(int,float)) else '--'
    marker(.9,2.65,1.25,'🌡️ {0} · 💧 {1} · ☀️ {2}'.format(ttxt,htxt,ltxt),'#5485F6',size=7)
    marker(4.3,3.05,3.03,'💡 '+('ON' if light is True else 'OFF' if light is False else '--'),light_color)
    marker(2.25,4.15,3.02,'🌀 '+('ON' if fan is True else 'OFF' if fan is False else '--'),fan_color)
    marker(7.1,.7,.65,'📡 Node B: '+('Online' if online else 'Offline'),'#4ABBA9' if online else '#E68CA7')

    fig.update_layout(
        height=490, paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
        margin=dict(l=0,r=0,t=5,b=0),
        font=dict(family='Arial, sans-serif',color='#344E87'),
        scene=dict(
            xaxis=dict(visible=False,range=[-.5,8.8]),
            yaxis=dict(visible=False,range=[-.6,6.7]),
            zaxis=dict(visible=False,range=[-.3,4.0]),
            aspectmode='manual',aspectratio=dict(x=1.35,y=1.03,z=.67),
            bgcolor='rgba(255,255,255,1)',
            camera=dict(eye=dict(x=1.5,y=-1.85,z=1.25),up=dict(x=0,y=0,z=1)),
            dragmode='orbit',
        ),
        uirevision='n06-room-camera-v1',
        showlegend=False,
    )
    return fig


# --- Session login: connect ONLY when the user clicks the button. ---
if "n06_live_client" not in st.session_state:
    st.session_state["n06_live_client"] = None
if "n06_login_error" not in st.session_state:
    st.session_state["n06_login_error"] = ""

with st.sidebar:
    st.markdown('<div class="sidebar-mark">🏠</div><div class="sidebar-heading">Kết nối MQTT</div>',
                unsafe_allow_html=True)
    with st.form("mqtt_login_form", clear_on_submit=False):
        username = st.text_input("MQTT username", value="smartroom", key="n06_user")
        password = st.text_input("MQTT password", type="password", key="n06_password")
        login_clicked = st.form_submit_button("↪  Đăng nhập", use_container_width=True)

    if login_clicked:
        if not username.strip() or not password:
            st.session_state["n06_login_error"] = "Vui lòng nhập đủ tài khoản và mật khẩu."
        else:
            old = st.session_state.get("n06_live_client")
            if old:
                old.close()
            st.session_state["n06_live_client"] = None
            try:
                st.session_state["n06_live_client"] = LiveMQTT(username.strip(), password)
                st.session_state["n06_login_error"] = ""
                st.rerun()
            except (OSError, ValueError, TimeoutError, RuntimeError) as err:
                st.session_state["n06_login_error"] = f"Không thể kết nối: {err}"

    live = st.session_state["n06_live_client"]
    if st.session_state["n06_login_error"]:
        st.error(st.session_state["n06_login_error"])
    elif live:
        current = live.snapshot()
        if current["connected"]:
            st.success("✓ Đã đăng nhập MQTT")
        elif current.get("error"):
            st.error("Lỗi MQTT: " + current["error"])
        else:
            st.info("Đang kết nối MQTT…")
        if st.button("Ngắt kết nối", use_container_width=True, key="n06_logout"):
            live.close()
            st.session_state["n06_live_client"] = None
            st.rerun()

st.markdown(
    '<div class="topbar">'
    '<div class="brand">⌂ &nbsp;Smart Room <span>Control Center</span></div>'
    '<div class="top-icons">♧ ⚙</div>'
    '</div>', unsafe_allow_html=True
)


@st.fragment(run_every="3s")
def render_dashboard():
    events = fetch_events()
    live = st.session_state.get("n06_live_client")
    snap = live.snapshot() if live else {"connected":False,"status":None,"error":"",
                                        "state":{},"telemetry":{},"last_ack":{},"last_at":{}}
    connected = bool(snap.get("connected"))
    node_b = connected and snap.get("status") == "online"
    times = snap.get("last_at") or {}
    # Telemetry is 2-second samples in the Node A firmware; stale data stays unknown.
    sensor_live = connected and (time.time()-times.get("telemetry",0) <= 35)
    telem = (snap.get("telemetry") or {}) if sensor_live else {}
    state_msg = snap.get("state") or {}
    actual = state_msg.get("actual_state") if isinstance(state_msg.get("actual_state"), dict) else {}
    fan = actual.get("fan") if node_b and type(actual.get("fan")) is bool else None
    light = actual.get("light") if node_b and type(actual.get("light")) is bool else None
    temp = telem.get("temperature_c") if sensor_live else None
    humidity = telem.get("humidity_pct") if sensor_live else None
    lux = telem.get("light_lux") if sensor_live else None
    door = telem.get("door_open") if sensor_live and type(telem.get("door_open")) is bool else None
    mode = state_msg.get("mode", "") if node_b else ""

    # Register completed UI commands as discrete N06 events, at most once per command_id.
    ack = snap.get("last_ack") or {}
    ack_id = ack.get("command_id", "")
    processed = st.session_state.setdefault("n06_recorded_ack", set())
    if isinstance(ack_id, str) and ack_id.startswith("ui-") and ack_id not in processed:
        processed.add(ack_id)
        status = str(ack.get("status", "UNKNOWN"))
        etype = "UI_COMMAND_APPLIED" if status == "APPLIED" else "UI_COMMAND_REJECTED"
        try:
            recorder().record(
                etype, "nodeB", "INFO" if status == "APPLIED" else "WARNING",
                description=f"Điều khiển trên Dashboard: {status}", command_id=ack_id,
                details=ack,
            )
            events = fetch_events()
        except (sqlite3.Error, OSError) as err:
            st.toast(f"Không lưu được sự kiện: {err}")

    pills = (
        status_pill("MQTT Connected" if connected else "MQTT Disconnected", connected)
        +status_pill("Node B Online" if node_b else "Node B Offline", node_b)
        +status_pill("Node A Live Data" if sensor_live else "Node A No Live Data", sensor_live)
    )
    st.markdown(f'<div class="status-row">{pills}</div>', unsafe_allow_html=True)

    cards = [
        ("Nhiệt độ", fmt(temp,"°C",1), "🌡️", "temp"),
        ("Độ ẩm", fmt(humidity,"%",0), "💧", "humidity"),
        ("Ánh sáng", fmt(lux," lux",0), "☀️", "lux"),
        ("Cửa", "Mở" if door is True else "Đóng" if door is False else "—", "🚪", "door"),
        ("Quạt", format_state(fan), "🌀", "fan"),
        ("Đèn", format_state(light), "💡", "light"),
    ]
    st.markdown('<div class="metrics-grid">'+''.join(metric_card(*c) for c in cards)+'</div>',
                unsafe_allow_html=True)

    control_col, room_col, info_col = st.columns([1.12,2.46,1.20],gap="medium")
    with control_col:
        with st.container(border=True):
            st.markdown('<div class="section-heading">🎛️ Điều khiển thiết bị</div>',
                        unsafe_allow_html=True)
            can_send = bool(live and node_b)
            for target, icon, label, value in (("fan","🌀","Quạt",fan),("light","💡","Đèn",light)):
                st.markdown(f'<div class="control-title">{icon} {label}</div>',unsafe_allow_html=True)
                lcol, mcol, rcol = st.columns(3, gap="small")
                with lcol:
                    clicked_on = st.button("Bật", use_container_width=True,
                                           disabled=not can_send, key=f"{target}_on")
                with mcol:
                    clicked_off = st.button("Tắt", use_container_width=True,
                                            disabled=not can_send, key=f"{target}_off")
                with rcol:
                    clicked_auto = st.button("↩ AUTO", use_container_width=True,
                                             disabled=not can_send, key=f"{target}_auto")
                st.markdown(f'<div class="device-result {"on" if value is True else "off"}">'
                            f'{escape(format_state(value))}</div>',unsafe_allow_html=True)
                if clicked_on or clicked_off or clicked_auto:
                    try:
                        if clicked_auto:
                            desired = None
                            action = "RELEASE"
                            action_label = "TRỞ VỀ AUTO"
                        elif clicked_on:
                            desired = True
                            action = "ON"
                            action_label = "BẬT"
                        else:
                            desired = False
                            action = "OFF"
                            action_label = "TẮT"

                        cid = live.publish(target, desired)
                        st.session_state["n06_pending"] = (cid, time.time())
                        recorder().record(
                            "UI_COMMAND_SENT", "nodeB", "INFO",
                            description=f"Gửi lệnh {label} {action_label}",
                            command_id=cid,
                            details={"target": target, "action": action},
                        )
                        st.toast("Đã gửi yêu cầu đến Node B")
                    except (OSError, ValueError, ConnectionError, RuntimeError, TimeoutError, sqlite3.Error) as err:
                        st.error(f"Không gửi được lệnh: {err}")

            pending = st.session_state.get("n06_pending")
            if pending:
                cid, sent_at = pending
                if ack.get("command_id") == cid:
                    if ack.get("status") == "APPLIED":
                        st.success("✓ Thiết bị đã phản hồi: APPLIED")
                    else:
                        st.error("Lệnh bị từ chối: "+str(ack.get("reason_code","UNKNOWN")))
                elif time.time()-sent_at <= 11:
                    st.info("Đang chờ phản hồi từ Node B…")
                else:
                    st.warning("Hết thời gian chờ ACK từ Node B.")
                    logged_timeouts = st.session_state.setdefault("n06_logged_timeouts", set())
                    if cid not in logged_timeouts:
                        logged_timeouts.add(cid)
                        try:
                            recorder().record("UI_COMMAND_TIMEOUT", "nodeB", "WARNING",
                                              description="Dashboard không nhận ACK trong 11 giây",
                                              command_id=cid, details={"origin":"n06_dashboard"})
                        except (sqlite3.Error, OSError):
                            pass

    with room_col:
        with st.container(border=True):
            st.markdown('<div class="section-heading">⬡ Mô phỏng phòng thông minh</div>',
                        unsafe_allow_html=True)
            fig = draw_room_3d(
                fan=fan, light=light, door=door, temp=temp,
                humidity=humidity, lux=lux, online=node_b,mode=mode,live_state=node_b,
            )
            st.plotly_chart(
                fig, use_container_width=True, key="n06_plotly_room",
                config={"displaylogo":False,"scrollZoom":True,"displayModeBar":False},
            )
            st.markdown('<div class="room-tip">Kéo chuột để xoay 360° · Cuộn để phóng to</div>',
                        unsafe_allow_html=True)

    with info_col:
        with st.container(border=True):
            st.markdown('<div class="section-heading">🔔 Trạng thái & Cảnh báo</div>',
                        unsafe_allow_html=True)
            device_statuses=[
                ("📶 Kết nối MQTT", "Đã kết nối" if connected else "Mất kết nối",connected),
                ("🖥️ Node B", "Online" if node_b else "Offline",node_b),
                ("📡 Node A", "Có dữ liệu" if sensor_live else "Chưa có dữ liệu",sensor_live),
            ]
            for label,val,ok in device_statuses:
                st.markdown(
                    '<div class="event-row">'
                    f'<span class="event-name">{escape(label)}</span>'
                    f'<span style="float:right;color:{"#198050" if ok else "#ca4b80"};font-weight:750">{escape(val)}</span>'
                    '</div>',unsafe_allow_html=True,
                )
            warnings=[]
            if isinstance(temp,(int,float)) and temp>=35:
                warnings.append("🌡️ Nhiệt độ vượt 35°C")
            if door is True:
                warnings.append("🚪 Cửa đang mở")
            if not node_b:
                warnings.append("Node B chưa sẵn sàng")
            if warnings:
                for txt in warnings[:2]:
                    st.markdown(f'<div class="summary-strip warn">⚠ {escape(txt)}</div>',
                                unsafe_allow_html=True)
            else:
                st.markdown('<div class="summary-strip">✓ Hệ thống hoạt động bình thường</div>',
                            unsafe_allow_html=True)

            st.markdown('<div class="section-heading" style="margin:19px 0 5px">📋 Sự kiện gần đây</div>',
                        unsafe_allow_html=True)
            if not events.empty:
                for _,evt in events.head(3).iterrows():
                    st.markdown(
                        '<div class="event-row">'
                        f'<span class="event-name">{escape(evt["event_type"])}</span>'
                        f'<span class="event-date">{escape(vn_time(evt["timestamp_utc"]))}</span>'
                        '</div>',unsafe_allow_html=True,
                    )
            else:
                st.markdown('<div class="device-result">Chưa ghi nhận sự kiện</div>',
                            unsafe_allow_html=True)

            # Keep N06 evidence accessible without restoring the three bottom tabs.
            with st.popover("Xem lịch sử N06",use_container_width=True):
                if events.empty:
                    st.info("Chưa có sự kiện được lưu.")
                else:
                    view=events.copy()
                    view["Thời gian"] = pd.to_datetime(
                        view["timestamp_utc"],utc=True,errors="coerce"
                    ).dt.tz_convert("Asia/Ho_Chi_Minh").dt.strftime("%d/%m %H:%M:%S")
                    st.dataframe(view[["Thời gian","device_id","event_type","severity","description"]],
                                 hide_index=True,use_container_width=True,height=320)
                    st.download_button(
                        "Xuất CSV",events.to_csv(index=False).encode("utf-8-sig"),
                        file_name="smart_room_N06_events.csv",mime="text/csv",
                    )

    if live and live.snapshot().get("error") and not connected:
        st.error("MQTT: "+str(snap["error"]))

render_dashboard()

import re
import urllib.parse
import streamlit as st
import streamlit.components.v1 as components
import sqlite3
import hashlib
import os
import uuid
import html
import io
import base64
import random
import requests
import smtplib
import zipfile
import sys
import traceback
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from PIL import Image, ImageDraw, ImageFont
from google import genai
from google.genai import types

# -----------------------------------------------------------------------------
# 1. DATABASE SETUP & SECURITY
# -----------------------------------------------------------------------------
def resolve_db_path():
    candidates = [
        os.path.join(os.path.expanduser("~/.kai_data"), "kai_memory.db"),
        "/tmp/kai_memory.db",
        "kai_memory.db",
    ]
    for path in candidates:
        try:
            folder = os.path.dirname(path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            test_conn = sqlite3.connect(path, timeout=5.0)
            test_conn.close()
            return path
        except Exception:
            continue
    return ":memory:"

DB_PATH = resolve_db_path()

def get_db_connection():
    return sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)

def init_db():
    try:
        with get_db_connection() as conn:
            c = conn.cursor()
            c.execute('''CREATE TABLE IF NOT EXISTS users 
                         (email TEXT PRIMARY KEY, password_hash TEXT, salt TEXT, verified INTEGER DEFAULT 1, reset_code TEXT)''')
            
            c.execute('''CREATE TABLE IF NOT EXISTS chats
                         (session_id TEXT PRIMARY KEY, email TEXT, title TEXT, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)''')
            
            c.execute('''CREATE TABLE IF NOT EXISTS messages 
                         (id INTEGER PRIMARY KEY AUTOINCREMENT, 
                         email TEXT, role TEXT, content TEXT, session_id TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)''')
            
            c.execute("PRAGMA table_info(users)")
            user_cols = [info[1] for info in c.fetchall()]
            if 'salt' not in user_cols:
                c.execute("ALTER TABLE users ADD COLUMN salt TEXT")
            if 'verified' not in user_cols:
                c.execute("ALTER TABLE users ADD COLUMN verified INTEGER DEFAULT 1")
            if 'reset_code' not in user_cols:
                c.execute("ALTER TABLE users ADD COLUMN reset_code TEXT")
                
            c.execute("PRAGMA table_info(messages)")
            if 'session_id' not in [info[1] for info in c.fetchall()]:
                c.execute("ALTER TABLE messages ADD COLUMN session_id TEXT DEFAULT 'default'")
                c.execute("INSERT OR IGNORE INTO chats (session_id, email, title) SELECT 'default', email, 'Legacy Chat' FROM users")
                
            conn.commit()
    except Exception:
        pass

init_db()

def hash_password(password, salt=None):
    if salt is None:
        salt = os.urandom(16).hex()
    key = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), 100000).hex()
    return key, salt

def is_valid_email(email):
    return re.match(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", email) is not None

# -----------------------------------------------------------------------------
# 1.5 PROFESSIONAL AUTOMATED EMAIL SYSTEM (BREVO SMTP)
# -----------------------------------------------------------------------------
def send_kai_email(to_email, subject, html_body):
    smtp_server = "smtp-relay.brevo.com"
    smtp_port = 587
    sender_email = st.secrets.get("BREVO_SENDER_EMAIL") or os.environ.get("BREVO_SENDER_EMAIL")
    smtp_password = st.secrets.get("BREVO_SMTP_KEY") or os.environ.get("BREVO_SMTP_KEY")
    
    if not sender_email or not smtp_password:
        return False, "SMTP credentials not configured."
    
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"KAI Assistant <{sender_email}>"
        msg["To"] = to_email
        msg.attach(MIMEText(html_body, "html"))
        
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(sender_email, smtp_password)
            server.sendmail(sender_email, to_email, msg.as_string())
        return True, "Success"
    except Exception as e:
        return False, str(e)

def send_welcome_email(to_email):
    subject = "Welcome to KAI — Your Digital Assistant"
    html_body = f"""
    <div style="background-color: #131314; color: #e3e3e3; padding: 30px; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; border-radius: 12px;">
        <div style="text-align: center; margin-bottom: 20px;">
            <h1 style="background: linear-gradient(74deg, #4285f4 0%, #9b72cb 35%, #d96570 70%); -webkit-background-clip: text; -webkit-text-fill-color: transparent; font-size: 2.5rem; margin: 0;">KAI</h1>
            <p style="color: #8e9196; font-size: 1rem;">Exclusive Digital Assistant</p>
        </div>
        <div style="background-color: #1e1f20; padding: 25px; border-radius: 12px; border: 1px solid #333537;">
            <h2 style="color: #ffffff; margin-top: 0;">Welcome aboard!</h2>
            <p>Hello <code>{to_email}</code>,</p>
            <p>Your account has been successfully created. You now have full access to high-speed text reasoning, custom watermarked image generation, live code execution, and secure cloud memory.</p>
            <p style="margin-top: 25px; color: #8e9196; font-size: 0.9rem;">Developed by Kinel de Silva.</p>
        </div>
    </div>
    """
    return send_kai_email(to_email, subject, html_body)

def send_login_notification_email(to_email):
    subject = "Security Alert: New Login to KAI"
    html_body = f"""
    <div style="background-color: #131314; color: #e3e3e3; padding: 30px; font-family: 'Segoe UI', sans-serif; border-radius: 12px;">
        <div style="background-color: #1e1f20; padding: 25px; border-radius: 12px; border: 1px solid #333537;">
            <h2 style="color: #4285f4; margin-top: 0;">Successful Login Notification</h2>
            <p>Hello <code>{to_email}</code>,</p>
            <p>We detected a successful login to your KAI account.</p>
            <p style="color: #8e9196; font-size: 0.85rem; margin-top: 20px;">If this was you, no action is needed.</p>
        </div>
    </div>
    """
    return send_kai_email(to_email, subject, html_body)

def send_password_reset_email(to_email, reset_code):
    subject = "KAI Password Reset Request"
    html_body = f"""
    <div style="background-color: #131314; color: #e3e3e3; padding: 30px; font-family: 'Segoe UI', sans-serif; border-radius: 12px;">
        <div style="background-color: #1e1f20; padding: 25px; border-radius: 12px; border: 1px solid #333537;">
            <h2 style="color: #d96570; margin-top: 0;">Password Reset Code</h2>
            <p>You requested a password reset for your KAI account (<code>{to_email}</code>).</p>
            <p>Your secure verification code is:</p>
            <div style="background-color: #282a2c; padding: 15px; text-align: center; font-size: 1.8rem; font-weight: bold; letter-spacing: 3px; color: #a8c7fa; border-radius: 8px; margin: 20px 0;">
                {reset_code}
            </div>
            <p style="color: #8e9196; font-size: 0.85rem;">If you did not request this, please ignore this email.</p>
        </div>
    </div>
    """
    return send_kai_email(to_email, subject, html_body)

# -----------------------------------------------------------------------------
# 2. USER AUTHENTICATION HELPERS
# -----------------------------------------------------------------------------
def create_user(email, password):
    email = email.strip().lower()
    if not is_valid_email(email): return "invalid_email"
    if len(password) < 6: return "weak_password"
    pwd_hash, salt = hash_password(password)
    try:
        with get_db_connection() as conn:
            c = conn.cursor()
            c.execute("INSERT INTO users (email, password_hash, salt, verified) VALUES (?, ?, ?, 1)", (email, pwd_hash, salt))
            conn.commit()
        send_welcome_email(email)
        return "success"
    except sqlite3.IntegrityError:
        return "exists"

def verify_user(email, password):
    email = email.strip().lower()
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT password_hash, salt FROM users WHERE email = ?", (email,))
        result = c.fetchone()
    if result:
        stored_hash, salt = result[0], result[1]
        if salt is None: return False
        computed_hash, _ = hash_password(password, salt)
        if stored_hash == computed_hash: return True
    return False

def request_password_reset(email):
    email = email.strip().lower()
    if not is_valid_email(email): return "invalid_email"
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT email FROM users WHERE email = ?", (email,))
        if not c.fetchone(): return "not_found"
        code = str(random.randint(100000, 999999))
        c.execute("UPDATE users SET reset_code = ? WHERE email = ?", (code, email))
        conn.commit()
    send_password_reset_email(email, code)
    return "success"

def reset_user_password_with_code(email, code, new_password):
    email = email.strip().lower()
    if len(new_password) < 6: return "weak_password"
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT reset_code FROM users WHERE email = ?", (email,))
        row = c.fetchone()
        if not row or row[0] != code: return "invalid_code"
        pwd_hash, salt = hash_password(new_password)
        c.execute("UPDATE users SET password_hash = ?, salt = ?, reset_code = NULL WHERE email = ?", (pwd_hash, salt, email))
        conn.commit()
    return "success"

def get_user_chats(email):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT session_id, title FROM chats WHERE email = ? ORDER BY updated_at DESC", (email,))
        return [{"session_id": row[0], "title": row[1]} for row in c.fetchall()]

def create_chat(email, session_id, title):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("""
            INSERT INTO chats (session_id, email, title) 
            VALUES (?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET 
                title = excluded.title,
                updated_at = CURRENT_TIMESTAMP
        """, (session_id, email, title))
        conn.commit()

def update_chat_timestamp(session_id):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("UPDATE chats SET updated_at = CURRENT_TIMESTAMP WHERE session_id = ?", (session_id,))
        conn.commit()

def load_chat_history(session_id):
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT role, content FROM messages WHERE session_id = ? ORDER BY id ASC", (session_id,))
        return [{"role": row[0], "content": row[1]} for row in c.fetchall()]

def save_message(email, role, content, session_id):
    if email and session_id:
        with get_db_connection() as conn:
            c = conn.cursor()
            c.execute("INSERT INTO messages (email, role, content, session_id) VALUES (?, ?, ?, ?)", 
                      (email, role, content, session_id))
            conn.commit()
        update_chat_timestamp(session_id)

# -----------------------------------------------------------------------------
# 3. PAGE CONFIG & SESSION STATE
# -----------------------------------------------------------------------------
st.set_page_config(page_title="KAI", page_icon="K", layout="centered", initial_sidebar_state="expanded")

DRAW_TOPICS = [
    "cat", "pizza", "rocket", "tree", "sun", "umbrella", "car", "house",
    "guitar", "fish", "crown", "ice cream", "bicycle", "glasses", "backpack",
    "cactus", "airplane", "sword", "diamond", "banana", "clock", "robot",
    "campfire", "sailboat", "donut", "butterfly", "key", "mountain", "snowman", "chair"
]

def pick_random_draw_topic(exclude=None):
    pool = [t for t in DRAW_TOPICS if t != exclude] or DRAW_TOPICS
    return random.choice(pool)

if "logged_in_user" not in st.session_state: st.session_state.logged_in_user = None
if "messages" not in st.session_state: st.session_state.messages = []
if "current_session_id" not in st.session_state: st.session_state.current_session_id = str(uuid.uuid4())
if "kai_view_active" not in st.session_state: st.session_state.kai_view_active = False
if "easter_egg_unlocked" not in st.session_state: st.session_state.easter_egg_unlocked = False
if "gravity_mode_active" not in st.session_state: st.session_state.gravity_mode_active = False
if "banana_persistent_active" not in st.session_state: st.session_state.banana_persistent_active = False
if "volcano_persistent_active" not in st.session_state: st.session_state.volcano_persistent_active = False
if "draw_game_open" not in st.session_state: st.session_state.draw_game_open = False
if "draw_topic" not in st.session_state: st.session_state.draw_topic = pick_random_draw_topic()
if "draw_attempts" not in st.session_state: st.session_state.draw_attempts = 0
if "draw_last_guess" not in st.session_state: st.session_state.draw_last_guess = ""
if "draw_matched" not in st.session_state: st.session_state.draw_matched = False
if "gd_game_open" not in st.session_state: st.session_state.gd_game_open = False
if "gorilla_game_open" not in st.session_state: st.session_state.gorilla_game_open = False
if "easter_egg_status" not in st.session_state: st.session_state.easter_egg_status = ""

def reset_draw_round(exclude_current=True):
    st.session_state.draw_topic = pick_random_draw_topic(
        st.session_state.draw_topic if exclude_current else None
    )
    st.session_state.draw_attempts = 0
    st.session_state.draw_last_guess = ""
    st.session_state.draw_matched = False

def apply_easter_egg_code(raw_code):
    code = (raw_code or "").strip().lower()
    if not code:
        return False
    if code == "risinudino":
        st.session_state.gravity_mode_active = True
        st.session_state.easter_egg_status = ""
        return True
    if code == "bananavidul":
        st.session_state.banana_persistent_active = True
        st.session_state.easter_egg_status = ""
        return True
    if code == "volcanodumb":
        st.session_state.volcano_persistent_active = True
        st.session_state.easter_egg_status = ""
        return True
    if code == "subtocakekinggd":
        st.session_state.gd_game_open = True
        st.session_state.gorilla_game_open = False
        st.session_state.draw_game_open = False
        st.session_state.easter_egg_status = ""
        return True
    if code == "gorrilacapper":
        st.session_state.gorilla_game_open = True
        st.session_state.gd_game_open = False
        st.session_state.draw_game_open = False
        st.session_state.easter_egg_status = ""
        return True
    if code == "lock":
        st.session_state.easter_egg_unlocked = False
        st.session_state.gd_game_open = False
        st.session_state.gorilla_game_open = False
        st.session_state.easter_egg_status = ""
        return True
    st.session_state.easter_egg_status = "Invalid code."
    return False

@st.cache_data(show_spinner=False)
def build_windows_zip(source_code: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("kai.py", source_code)
        zf.writestr(
            "Run_KAI.bat",
            "@echo off\r\ntitle KAI Assistant Launcher\r\npython -m streamlit run kai.py\r\npause\r\n",
        )
    buf.seek(0)
    return buf.getvalue()

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Press+Start+2P&display=swap');

    html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stSidebar"], [data-testid="stAppViewBlockContainer"], .main {
        background-color: #131314 !important; color: #e3e3e3 !important;
    }
    [data-testid="stBottom"], [data-testid="stBottom"] > div, [data-testid="stBottom"] > div > div, [data-testid="stBottomBlockContainer"] {
        background: #131314 !important; background-color: #131314 !important;
    }
    html, body, .stApp, p, li, h1, h2, h3, h4, h5, h6, input, textarea {
        font-family: 'Google Sans', 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif !important; -webkit-font-smoothing: antialiased;
    }
    #MainMenu, footer, [data-testid="stDecoration"], [data-testid="stStatusWidget"] {
        display: none !important; visibility: hidden !important;
    }
    [data-testid="stHeader"] { background-color: transparent !important; box-shadow: none !important; }
    .block-container { padding-top: 2rem !important; padding-bottom: 6rem !important; max-width: 760px !important; }
    
    button[data-testid="stBaseButton-primary"] {
        background: linear-gradient(135deg, #4285f4 0%, #9b72cb 50%, #d96570 100%) !important;
        border: none !important; color: white !important; font-weight: 600 !important;
        border-radius: 24px !important; padding: 0.5rem 1rem !important;
        transition: transform 0.2s ease, box-shadow 0.2s ease !important;
    }
    button[data-testid="stBaseButton-primary"]:hover {
        transform: translateY(-2px) !important; box-shadow: 0 6px 15px rgba(155, 114, 203, 0.4) !important;
    }
    
    button[data-testid="stBaseButton-secondary"] {
        border-radius: 12px !important; border: 1px solid #282a2c !important; background-color: #1e1f20 !important;
        transition: all 0.2s ease !important; width: 100% !important; display: block !important;
    }
    button[data-testid="stBaseButton-secondary"]:hover {
        border-color: #9b72cb !important; background-color: #282a2c !important;
    }
    
    [data-testid="stTextInput"] input {
        border-radius: 8px !important; border: 1px solid #3e4145 !important;
        background-color: #1a1b1c !important; color: #ffffff !important;
    }
    
    /* HIDE THE INTERNAL DRAWING PAYLOAD BRIDGE */
    .st-key-kai_draw_payload_box {
        position: fixed !important;
        left: -9999px !important;
        top: -9999px !important;
        width: 1px !important;
        height: 1px !important;
        opacity: 0 !important;
        overflow: hidden !important;
        pointer-events: none !important;
    }

    /* CHAT INPUT STYLING */
    [data-testid="stChatInput"] {
        background-color: #1e1f20 !important; border: 1px solid #333537 !important;
        border-radius: 32px !important; padding: 0.2rem 1rem !important; 
        box-shadow: 0 4px 20px rgba(0, 0, 0, 0.4) !important;
    }
    [data-testid="stChatInput"] * {
        background-color: transparent !important; color: #e3e3e3 !important;
    }
    [data-testid="stChatInput"] button {
        background-color: #282a2c !important; color: #e3e3e3 !important; border: none !important;
        border-radius: 50% !important; transition: all 0.2s ease !important;
    }
    [data-testid="stChatInput"] button:hover {
        background: linear-gradient(135deg, #4285f4, #9b72cb, #d96570) !important;
        color: white !important; transform: scale(1.05) !important;
    }

    [data-testid="stSidebar"] { background-color: #131314 !important; border-right: 1px solid #282a2c !important; }
    
    /* PIXEL GAMES TAB STYLING */
    .kai-pixel-title {
        font-family: 'Press Start 2P', monospace !important;
        font-size: 0.85rem !important;
        letter-spacing: 1px;
        background: linear-gradient(90deg, #38bdf8, #c084fc, #fb7185);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        margin: 0.4rem 0 0.8rem 0;
        display: inline-block;
    }
    [data-testid="stSidebar"] button[data-baseweb="tab"]:nth-of-type(2) p {
        font-family: 'Press Start 2P', monospace !important;
        font-size: 0.65rem !important;
        letter-spacing: 0.5px;
    }

    /* POPOVER STYLES */
    div[data-testid="stPopover"] button {
        background-color: #1e1f20 !important; color: #e3e3e3 !important; border: 1px solid #333537 !important;
        border-radius: 24px !important; padding: 0.35rem 1.2rem !important; font-weight: 600 !important;
        transition: all 0.2s ease !important;
    }
    div[data-testid="stPopover"] button:hover {
        background-color: #282a2c !important; border-color: #9b72cb !important;
    }
    [data-testid="stPopoverBody"] {
        background-color: #000000 !important; background: #000000 !important; border: 1px solid #282a2c !important;
        border-radius: 16px !important; box-shadow: 0 8px 24px rgba(0, 0, 0, 0.8) !important;
    }
    
    /* TOP-RIGHT PROFILE / SIGN IN */
    .st-key-profile_popover, .st-key-login_popover {
        position: fixed !important; top: 1.2rem !important; right: 1.5rem !important; z-index: 999999 !important;
    }

    /* PULSING LOADING TEXT NEXT TO LOGO */
    @keyframes kaiPulse {
        0%, 100% { opacity: 0.45; }
        50% { opacity: 1; }
    }
    .kai-loading-text {
        color: #8e9196;
        font-size: 0.85rem;
        font-weight: 500;
        margin-left: 0.35rem;
        animation: kaiPulse 1.4s infinite ease-in-out;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# -----------------------------------------------------------------------------
# 4.5 REAL UI GRAVITY & MULTI-BODY COLLISION OVERLAY (risinudino)
# -----------------------------------------------------------------------------
def render_gravity_physics_overlay():
    components.html(
        """
        <script>
        (function() {
            const parentDoc = window.parent.document;
            const parentWin = window.parent;
            if (parentWin.__kaiStopGravity) {
                parentWin.__kaiStopGravity();
            }

            const closeBtn = parentDoc.createElement("button");
            closeBtn.id = "kai-gravity-close";
            closeBtn.type = "button";
            closeBtn.innerHTML = "✕";
            closeBtn.style.cssText = `
                position: fixed;
                top: 16px;
                right: 18px;
                z-index: 2147483647;
                width: 44px;
                height: 44px;
                border-radius: 50%;
                border: 2px solid #ff6b6b;
                background: #1e1f20;
                color: #ffffff;
                font-size: 20px;
                font-weight: 700;
                cursor: pointer;
                display: flex;
                align-items: center;
                justify-content: center;
                box-shadow: 0 4px 16px rgba(0, 0, 0, 0.75);
            `;
            parentDoc.body.appendChild(closeBtn);

            const selectors = [
                "button:not(#kai-gravity-close):not(#kai-banana-close):not(#kai-volcano-close)",
                "[data-testid='stChatInput']",
                "h1", "h2", "h3", "p",
                "[data-testid='stCodeBlock']"
            ];

            const uiElements = Array.from(parentDoc.querySelectorAll(selectors.join(",")))
                .filter(el => {
                    if (!el || el.id === "kai-gravity-close") return false;
                    if (el.closest("#kai-banana-overlay") || el.closest("#kai-volcano-overlay")) return false;
                    const rect = el.getBoundingClientRect();
                    return (
                        rect.width >= 24 &&
                        rect.height >= 16 &&
                        rect.width < parentWin.innerWidth * 0.92 &&
                        rect.height < parentWin.innerHeight * 0.65
                    );
                })
                .slice(0, 26);

            const bodies = uiElements.map(el => {
                const rect = el.getBoundingClientRect();
                const origStyle = el.getAttribute("style") || "";
                const radius = Math.max(12, Math.hypot(rect.width, rect.height) * 0.36);
                const mass = Math.max(1.2, (rect.width * rect.height) / 3600);

                el.style.position = "fixed";
                el.style.left = "0px";
                el.style.top = "0px";
                el.style.width = rect.width + "px";
                el.style.margin = "0";
                el.style.zIndex = "2147483641";
                el.style.cursor = "grab";
                el.style.willChange = "transform";
                el.style.touchAction = "none";

                return {
                    el,
                    origStyle,
                    x: rect.left,
                    y: rect.top,
                    w: rect.width,
                    h: rect.height,
                    r: radius,
                    mass,
                    vx: (Math.random() - 0.5) * 4.5,
                    vy: -2.2 - Math.random() * 3.5,
                    angle: 0,
                    vAngle: (Math.random() - 0.5) * 0.05,
                    dragging: false,
                    lastX: 0,
                    lastY: 0,
                    lastT: performance.now()
                };
            });

            let activeBody = null;
            let offsetX = 0;
            let offsetY = 0;
            let rafId = null;
            let stopped = false;

            function onPointerMove(e) {
                if (!activeBody || !activeBody.dragging) return;
                const now = performance.now();
                const dt = Math.max(8, now - activeBody.lastT);
                const newX = e.clientX - offsetX;
                const newY = e.clientY - offsetY;
                activeBody.vx = ((e.clientX - activeBody.lastX) / dt) * 16;
                activeBody.vy = ((e.clientY - activeBody.lastY) / dt) * 16;
                activeBody.x = newX;
                activeBody.y = newY;
                activeBody.lastX = e.clientX;
                activeBody.lastY = e.clientY;
                activeBody.lastT = now;
            }

            function onPointerUp() {
                if (!activeBody) return;
                activeBody.dragging = false;
                activeBody.el.style.cursor = "grab";
                activeBody.el.style.zIndex = "2147483641";
                activeBody.vx = Math.max(-36, Math.min(36, activeBody.vx));
                activeBody.vy = Math.max(-36, Math.min(36, activeBody.vy));
                activeBody.vAngle = activeBody.vx * 0.0045;
                activeBody = null;
            }

            function onKeyDown(e) {
                if (e.key === "x" || e.key === "X" || e.key === "Escape") {
                    stopGravity();
                }
            }

            const handlers = [];
            bodies.forEach(b => {
                const downHandler = (e) => {
                    if (e.button !== undefined && e.button !== 0 && e.pointerType === "mouse") return;
                    e.preventDefault();
                    e.stopPropagation();
                    activeBody = b;
                    b.dragging = true;
                    b.el.style.cursor = "grabbing";
                    b.el.style.zIndex = "2147483645";
                    const rect = b.el.getBoundingClientRect();
                    offsetX = e.clientX - rect.left;
                    offsetY = e.clientY - rect.top;
                    b.lastX = e.clientX;
                    b.lastY = e.clientY;
                    b.lastT = performance.now();
                    b.vx = 0;
                    b.vy = 0;
                };
                b.el.addEventListener("pointerdown", downHandler);
                handlers.push({ el: b.el, fn: downHandler });
            });

            parentWin.addEventListener("pointermove", onPointerMove, { passive: true });
            parentWin.addEventListener("pointerup", onPointerUp);
            parentWin.addEventListener("pointercancel", onPointerUp);
            parentWin.addEventListener("keydown", onKeyDown);

            function stopGravity() {
                if (stopped) return;
                stopped = true;
                if (rafId) cancelAnimationFrame(rafId);
                parentWin.removeEventListener("pointermove", onPointerMove);
                parentWin.removeEventListener("pointerup", onPointerUp);
                parentWin.removeEventListener("pointercancel", onPointerUp);
                parentWin.removeEventListener("keydown", onKeyDown);
                for (const h of handlers) {
                    h.el.removeEventListener("pointerdown", h.fn);
                }
                for (const b of bodies) {
                    if (b.origStyle) {
                        b.el.setAttribute("style", b.origStyle);
                    } else {
                        b.el.removeAttribute("style");
                    }
                }
                if (closeBtn.parentNode) closeBtn.remove();
                if (parentWin.__kaiStopGravity === stopGravity) {
                    delete parentWin.__kaiStopGravity;
                }
            }

            parentWin.__kaiStopGravity = stopGravity;
            closeBtn.addEventListener("pointerdown", (e) => {
                e.preventDefault();
                e.stopPropagation();
                stopGravity();
            });
            closeBtn.addEventListener("click", (e) => {
                e.preventDefault();
                e.stopPropagation();
                stopGravity();
            });

            function resolveCollisions() {
                const restitution = 0.78;
                for (let iter = 0; iter < 2; iter++) {
                    for (let i = 0; i < bodies.length; i++) {
                        for (let j = i + 1; j < bodies.length; j++) {
                            const a = bodies[i];
                            const b = bodies[j];
                            const ax = a.x + a.w * 0.5;
                            const ay = a.y + a.h * 0.5;
                            const bx = b.x + b.w * 0.5;
                            const by = b.y + b.h * 0.5;

                            const dx = bx - ax;
                            const dy = by - ay;
                            const dist = Math.hypot(dx, dy) || 0.001;
                            const minDist = a.r + b.r;

                            if (dist < minDist) {
                                const nx = dx / dist;
                                const ny = dy / dist;
                                const overlap = minDist - dist;

                                const invMassA = a.dragging ? 0 : 1 / a.mass;
                                const invMassB = b.dragging ? 0 : 1 / b.mass;
                                const invMassSum = invMassA + invMassB;
                                if (invMassSum === 0) continue;

                                const corrA = overlap * (invMassA / invMassSum);
                                const corrB = overlap * (invMassB / invMassSum);

                                if (!a.dragging) {
                                    a.x -= nx * corrA;
                                    a.y -= ny * corrA;
                                }
                                if (!b.dragging) {
                                    b.x += nx * corrB;
                                    b.y += ny * corrB;
                                }

                                if (iter === 0) {
                                    const rvx = b.vx - a.vx;
                                    const rvy = b.vy - a.vy;
                                    const velAlongNormal = rvx * nx + rvy * ny;
                                    if (velAlongNormal < 0) {
                                        const impulseMag = (-(1 + restitution) * velAlongNormal) / invMassSum;
                                        const ix = impulseMag * nx;
                                        const iy = impulseMag * ny;

                                        if (!a.dragging) {
                                            a.vx -= ix * invMassA;
                                            a.vy -= iy * invMassA;
                                            a.vAngle += (-nx * iy + ny * ix) * 0.0008;
                                        }
                                        if (!b.dragging) {
                                            b.vx += ix * invMassB;
                                            b.vy += iy * invMassB;
                                            b.vAngle -= (-nx * iy + ny * ix) * 0.0008;
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            const gravity = 0.62;
            const bounce = 0.68;
            const friction = 0.992;

            function step() {
                if (stopped) return;
                const vw = parentWin.innerWidth;
                const vh = parentWin.innerHeight;

                for (const b of bodies) {
                    if (!b.dragging) {
                        b.vy += gravity;
                        b.vx *= friction;
                        b.vy *= friction;
                        b.x += b.vx;
                        b.y += b.vy;
                        b.angle += b.vAngle;
                        b.vAngle *= 0.99;

                        if (b.y + b.h >= vh) {
                            b.y = vh - b.h;
                            b.vy = -b.vy * bounce;
                            b.vx *= 0.88;
                            b.vAngle *= 0.82;
                            if (Math.abs(b.vy) < 1.1) b.vy = 0;
                        }
                        if (b.y < 0) {
                            b.y = 0;
                            b.vy = -b.vy * bounce;
                        }
                        if (b.x + b.w >= vw) {
                            b.x = vw - b.w;
                            b.vx = -b.vx * bounce;
                        }
                        if (b.x < 0) {
                            b.x = 0;
                            b.vx = -b.vx * bounce;
                        }
                    }
                }

                resolveCollisions();

                for (const b of bodies) {
                    b.x = Math.max(0, Math.min(vw - b.w, b.x));
                    b.y = Math.max(0, Math.min(vh - b.h, b.y));
                    b.el.style.transform = `translate3d(${b.x.toFixed(1)}px, ${b.y.toFixed(1)}px, 0px) rotate(${b.angle.toFixed(3)}rad)`;
                }

                rafId = requestAnimationFrame(step);
            }

            rafId = requestAnimationFrame(step);
        })();
        </script>
        """,
        height=0,
    )

# -----------------------------------------------------------------------------
# 4.6 PERSISTENT FALLING BANANAS OVERLAY (bananavidul)
# -----------------------------------------------------------------------------
def render_banana_rain_overlay():
    components.html(
        """
        <script>
        (function() {
            const parentDoc = window.parent.document;
            const parentWin = window.parent;
            if (parentDoc.getElementById("kai-banana-overlay")) return;

            const overlay = parentDoc.createElement("div");
            overlay.id = "kai-banana-overlay";
            overlay.style.cssText = `
                position: fixed;
                inset: 0;
                z-index: 2147483640;
                pointer-events: none;
                overflow: hidden;
            `;

            const closeBtn = parentDoc.createElement("button");
            closeBtn.id = "kai-banana-close";
            closeBtn.type = "button";
            closeBtn.innerHTML = "✕";
            closeBtn.style.cssText = `
                position: fixed;
                top: 16px;
                right: 72px;
                z-index: 2147483647;
                width: 44px;
                height: 44px;
                border-radius: 50%;
                border: 2px solid #ffd43b;
                background: #1e1f20;
                color: #ffffff;
                font-size: 20px;
                font-weight: 700;
                cursor: pointer;
                pointer-events: auto;
                display: flex;
                align-items: center;
                justify-content: center;
                box-shadow: 0 4px 16px rgba(0, 0, 0, 0.65);
            `;

            overlay.appendChild(closeBtn);
            parentDoc.body.appendChild(overlay);

            let stopped = false;
            let rafId = null;
            let spawnTimer = 0;
            const bananas = [];

            function spawnBanana() {
                const vw = parentWin.innerWidth;
                const el = parentDoc.createElement("div");
                const size = 28 + Math.random() * 22;
                el.textContent = "🍌";
                el.style.cssText = `
                    position: fixed;
                    left: 0px;
                    top: 0px;
                    font-size: ${size}px;
                    line-height: 1;
                    pointer-events: none;
                    will-change: transform;
                    filter: drop-shadow(0 4px 8px rgba(0,0,0,0.45));
                `;
                overlay.appendChild(el);
                bananas.push({
                    el,
                    x: Math.random() * Math.max(40, vw - 40),
                    y: -50,
                    vy: 3.5 + Math.random() * 4.5,
                    vx: (Math.random() - 0.5) * 1.4,
                    angle: Math.random() * Math.PI * 2,
                    vAngle: (Math.random() - 0.5) * 0.14
                });
            }

            function onKeyDown(e) {
                if (e.key === "x" || e.key === "X" || e.key === "Escape") {
                    stopBananas();
                }
            }

            function stopBananas() {
                if (stopped) return;
                stopped = true;
                if (rafId) cancelAnimationFrame(rafId);
                parentWin.removeEventListener("keydown", onKeyDown);
                if (overlay.parentNode) overlay.remove();
                if (parentWin.__kaiStopBananas === stopBananas) {
                    delete parentWin.__kaiStopBananas;
                }
            }

            parentWin.__kaiStopBananas = stopBananas;
            parentWin.addEventListener("keydown", onKeyDown);
            closeBtn.addEventListener("pointerdown", (e) => {
                e.preventDefault();
                e.stopPropagation();
                stopBananas();
            });
            closeBtn.addEventListener("click", (e) => {
                e.preventDefault();
                e.stopPropagation();
                stopBananas();
            });

            spawnBanana();

            function step() {
                if (stopped) return;
                const vh = parentWin.innerHeight;
                const vw = parentWin.innerWidth;
                spawnTimer += 1;
                if (spawnTimer % 18 === 0 && bananas.length < 45) {
                    spawnBanana();
                }

                for (let i = bananas.length - 1; i >= 0; i--) {
                    const b = bananas[i];
                    b.y += b.vy;
                    b.x += b.vx;
                    b.angle += b.vAngle;
                    if (b.x < -40) b.x = vw + 20;
                    if (b.x > vw + 40) b.x = -20;

                    if (b.y > vh + 60) {
                        b.y = -45;
                        b.x = Math.random() * Math.max(40, vw - 40);
                        b.vy = 3.5 + Math.random() * 4.5;
                    }
                    b.el.style.transform = `translate3d(${b.x.toFixed(1)}px, ${b.y.toFixed(1)}px, 0px) rotate(${b.angle.toFixed(2)}rad)`;
                }

                rafId = requestAnimationFrame(step);
            }

            rafId = requestAnimationFrame(step);
        })();
        </script>
        """,
        height=0,
    )

# -----------------------------------------------------------------------------
# 4.65 PERSISTENT VOLCANO SCREEN BURN OVERLAY (volcanodumb)
# -----------------------------------------------------------------------------
def render_volcano_burn_overlay():
    components.html(
        """
        <script>
        (function() {
            const parentDoc = window.parent.document;
            const parentWin = window.parent;
            if (parentDoc.getElementById("kai-volcano-overlay")) return;

            const overlay = parentDoc.createElement("div");
            overlay.id = "kai-volcano-overlay";
            overlay.style.cssText = `
                position: fixed;
                inset: 0;
                z-index: 2147483640;
                pointer-events: none;
                overflow: hidden;
                background: radial-gradient(circle at 50% 100%, rgba(255, 90, 0, 0.34), rgba(140, 15, 0, 0.18) 55%, rgba(255, 60, 0, 0.25) 100%);
                box-shadow: inset 0 0 95px rgba(255, 69, 0, 0.85), inset 0 -40px 120px rgba(255, 140, 0, 0.7);
            `;

            const canvas = parentDoc.createElement("canvas");
            canvas.style.cssText = `
                position: fixed;
                inset: 0;
                width: 100%;
                height: 100%;
                pointer-events: none;
            `;
            overlay.appendChild(canvas);

            const closeBtn = parentDoc.createElement("button");
            closeBtn.id = "kai-volcano-close";
            closeBtn.type = "button";
            closeBtn.innerHTML = "✕";
            closeBtn.style.cssText = `
                position: fixed;
                top: 16px;
                right: 126px;
                z-index: 2147483647;
                width: 44px;
                height: 44px;
                border-radius: 50%;
                border: 2px solid #ff6b2b;
                background: #1e1f20;
                color: #ffffff;
                font-size: 20px;
                font-weight: 700;
                cursor: pointer;
                pointer-events: auto;
                display: flex;
                align-items: center;
                justify-content: center;
                box-shadow: 0 4px 16px rgba(0, 0, 0, 0.75);
            `;
            overlay.appendChild(closeBtn);
            parentDoc.body.appendChild(overlay);

            const ctx = canvas.getContext("2d");
            let stopped = false;
            let rafId = null;

            function resize() {
                canvas.width = parentWin.innerWidth;
                canvas.height = parentWin.innerHeight;
            }
            resize();
            parentWin.addEventListener("resize", resize);

            const flames = [];
            function spawnFlame(fromBottom) {
                const w = canvas.width;
                const h = canvas.height;
                flames.push({
                    x: Math.random() * w,
                    y: fromBottom ? h + 20 : Math.random() * h,
                    vx: (Math.random() - 0.5) * 1.8,
                    vy: -(2.5 + Math.random() * 5.2),
                    size: 18 + Math.random() * 42,
                    life: 1,
                    decay: 0.008 + Math.random() * 0.012,
                    isEmber: Math.random() < 0.35
                });
            }

            for (let i = 0; i < 95; i++) spawnFlame(false);

            function onKeyDown(e) {
                if (e.key === "x" || e.key === "X" || e.key === "Escape") {
                    stopBurn();
                }
            }

            function stopBurn() {
                if (stopped) return;
                stopped = true;
                if (rafId) cancelAnimationFrame(rafId);
                parentWin.removeEventListener("resize", resize);
                parentWin.removeEventListener("keydown", onKeyDown);
                if (overlay.parentNode) overlay.remove();
                if (parentWin.__kaiStopVolcano === stopBurn) {
                    delete parentWin.__kaiStopVolcano;
                }
            }

            parentWin.__kaiStopVolcano = stopBurn;
            parentWin.addEventListener("keydown", onKeyDown);
            closeBtn.addEventListener("pointerdown", (e) => {
                e.preventDefault();
                e.stopPropagation();
                stopBurn();
            });
            closeBtn.addEventListener("click", (e) => {
                e.preventDefault();
                e.stopPropagation();
                stopBurn();
            });

            function step() {
                if (stopped) return;
                const w = canvas.width;
                const h = canvas.height;

                ctx.clearRect(0, 0, w, h);

                const lavaGrad = ctx.createLinearGradient(0, h - 140, 0, h);
                lavaGrad.addColorStop(0, "rgba(255, 69, 0, 0)");
                lavaGrad.addColorStop(0.5, "rgba(255, 94, 0, 0.45)");
                lavaGrad.addColorStop(1, "rgba(255, 210, 40, 0.85)");
                ctx.fillStyle = lavaGrad;
                ctx.fillRect(0, h - 140, w, 140);

                while (flames.length < 130) spawnFlame(true);

                ctx.globalCompositeOperation = "lighter";
                for (let i = flames.length - 1; i >= 0; i--) {
                    const p = flames[i];
                    p.x += p.vx + Math.sin(p.y * 0.025) * 0.6;
                    p.y += p.vy;
                    p.life -= p.decay;

                    if (p.life <= 0 || p.y < -60) {
                        flames.splice(i, 1);
                        continue;
                    }

                    if (p.isEmber) {
                        ctx.fillStyle = `rgba(255, 220, 90, ${p.life})`;
                        ctx.beginPath();
                        ctx.arc(p.x, p.y, Math.max(2, p.size * 0.1), 0, Math.PI * 2);
                        ctx.fill();
                    } else {
                        const r = p.size * p.life;
                        const grad = ctx.createRadialGradient(p.x, p.y, 1, p.x, p.y, Math.max(4, r));
                        grad.addColorStop(0, `rgba(255, 245, 160, ${p.life * 0.9})`);
                        grad.addColorStop(0.45, `rgba(255, 105, 0, ${p.life * 0.75})`);
                        grad.addColorStop(1, "rgba(180, 15, 0, 0)");
                        ctx.fillStyle = grad;
                        ctx.beginPath();
                        ctx.arc(p.x, p.y, Math.max(4, r), 0, Math.PI * 2);
                        ctx.fill();
                    }
                }
                ctx.globalCompositeOperation = "source-over";

                rafId = requestAnimationFrame(step);
            }

            rafId = requestAnimationFrame(step);
        })();
        </script>
        """,
        height=0,
    )

def sync_persistent_overlays():
    if st.session_state.banana_persistent_active:
        render_banana_rain_overlay()
    if st.session_state.volcano_persistent_active:
        render_volcano_burn_overlay()

# -----------------------------------------------------------------------------
# 4.68 AI DRAWING MATCH GAME (LIVE CANVAS SCAN + CHECK BUTTON)
# -----------------------------------------------------------------------------
def guess_drawing_with_ai(image_bytes: bytes, target_topic: str) -> tuple[str, bool]:
    gemini_api_key = st.secrets.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if not gemini_api_key:
        return "no api key", False

    client = genai.Client(api_key=gemini_api_key)
    prompt = (
        "Look at this user sketch and guess the single main object or topic in 1-3 lowercase words. "
        "Reply with ONLY the guess and no punctuation."
    )
    models = ["gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
    guess = ""
    for model_name in models:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=image_bytes, mime_type="image/png"),
                    prompt,
                ],
            )
            if resp and resp.text:
                guess = re.sub(r"[^a-z0-9\s]", "", resp.text.strip().lower()).strip()
                if guess:
                    break
        except Exception:
            continue

    if not guess:
        return "unknown", False

    target_norm = re.sub(r"[^a-z0-9\s]", "", target_topic.strip().lower()).strip()
    matched = (guess == target_norm) or (target_norm in guess.split())
    return guess, matched

def render_drawing_game():
    topic = st.session_state.draw_topic
    matched = st.session_state.draw_matched

    st.markdown(
        f"""
        <div style="background:#0f1918;border:1px solid #1f3d39;border-radius:14px;padding:14px 16px;margin-bottom:0.85rem;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
                <div>
                    <div style="font-size:0.72rem;color:#5eead4;text-transform:uppercase;letter-spacing:0.08em;">Draw This Topic</div>
                    <div style="font-size:1.5rem;font-weight:700;color:#f0fdfa;">{html.escape(topic.upper())}</div>
                </div>
                <div style="text-align:right;font-size:0.88rem;color:#99f6e4;">
                    <div>Tries: <strong>{st.session_state.draw_attempts}</strong></div>
                    <div>Guess: <strong>{html.escape(st.session_state.draw_last_guess or "—")}</strong></div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if matched:
        st.success(f"Matched! KAI guessed **{st.session_state.draw_last_guess}**.")
        if st.button("Next Topic", key="draw_next_topic_btn", type="primary", use_container_width=True):
            reset_draw_round(exclude_current=True)
            st.rerun()
        return

    components.html(
        """
        <div style="background:#0c1413;border:1px solid #1c3532;border-radius:12px;padding:12px;color:#ecfdf5;font-family:sans-serif;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;flex-wrap:wrap;">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <button type="button" class="dg-swatch" data-color="#ffffff" style="width:22px;height:22px;border-radius:50%;border:2px solid #5eead4;background:#ffffff;cursor:pointer;"></button>
                    <button type="button" class="dg-swatch" data-color="#34d399" style="width:22px;height:22px;border-radius:50%;border:2px solid #1f3d39;background:#34d399;cursor:pointer;"></button>
                    <button type="button" class="dg-swatch" data-color="#38bdf8" style="width:22px;height:22px;border-radius:50%;border:2px solid #1f3d39;background:#38bdf8;cursor:pointer;"></button>
                    <button type="button" class="dg-swatch" data-color="#facc15" style="width:22px;height:22px;border-radius:50%;border:2px solid #1f3d39;background:#facc15;cursor:pointer;"></button>
                    <button type="button" class="dg-swatch" data-color="#f87171" style="width:22px;height:22px;border-radius:50%;border:2px solid #1f3d39;background:#f87171;cursor:pointer;"></button>
                    <button type="button" class="dg-swatch" data-color="#c084fc" style="width:22px;height:22px;border-radius:50%;border:2px solid #1f3d39;background:#c084fc;cursor:pointer;"></button>
                    <button type="button" class="dg-swatch" data-color="#fb923c" style="width:22px;height:22px;border-radius:50%;border:2px solid #1f3d39;background:#fb923c;cursor:pointer;"></button>
                    <input id="dg-color" type="color" value="#34d399" title="Custom color" style="width:28px;height:24px;border:none;background:none;cursor:pointer;padding:0;">
                    <button id="dg-eraser" type="button" style="padding:4px 9px;border-radius:7px;border:1px solid #244742;background:#132624;color:#ccfbf1;cursor:pointer;font-size:12px;">Eraser</button>
                    <input id="dg-size" type="range" min="2" max="28" value="7" style="width:82px;accent-color:#14b8a6;">
                </div>
                <div style="display:flex;align-items:center;gap:6px;">
                    <span id="dg-sync-state" style="font-size:11px;color:#5eead4;">Live scan</span>
                    <button id="dg-undo" type="button" style="padding:5px 10px;border-radius:7px;border:1px solid #244742;background:#132624;color:#ccfbf1;cursor:pointer;font-size:12px;">Undo</button>
                    <button id="dg-clear" type="button" style="padding:5px 10px;border-radius:7px;border:1px solid #244742;background:#132624;color:#ccfbf1;cursor:pointer;font-size:12px;">Clear</button>
                </div>
            </div>
            <canvas id="dg-canvas" width="700" height="420" style="width:100%;height:420px;display:block;border-radius:8px;background:#080e0d;touch-action:none;cursor:crosshair;"></canvas>
        </div>
        <script>
        (function() {
            const canvas = document.getElementById("dg-canvas");
            const ctx = canvas.getContext("2d");
            const colorInput = document.getElementById("dg-color");
            const sizeInput = document.getElementById("dg-size");
            const eraserBtn = document.getElementById("dg-eraser");
            const undoBtn = document.getElementById("dg-undo");
            const clearBtn = document.getElementById("dg-clear");
            const syncState = document.getElementById("dg-sync-state");
            const swatches = Array.from(document.querySelectorAll(".dg-swatch"));

            const BG = "#080e0d";
            let currentColor = "#34d399";
            let dirty = false;
            let lastSyncedUrl = "";

            function setActiveColor(hex, isEraser = false) {
                currentColor = hex;
                if (!isEraser) colorInput.value = hex;
                swatches.forEach(s => {
                    s.style.borderColor = (!isEraser && s.dataset.color === hex) ? "#5eead4" : "#1f3d39";
                });
                eraserBtn.style.borderColor = isEraser ? "#5eead4" : "#244742";
                eraserBtn.style.background = isEraser ? "#0d9488" : "#132624";
            }

            swatches.forEach(s => s.addEventListener("click", () => setActiveColor(s.dataset.color, false)));
            colorInput.addEventListener("input", () => setActiveColor(colorInput.value, false));
            eraserBtn.addEventListener("click", () => setActiveColor(BG, true));
            setActiveColor("#34d399", false);

            ctx.fillStyle = BG;
            ctx.fillRect(0, 0, canvas.width, canvas.height);

            const history = [];
            function saveSnapshot() {
                if (history.length > 25) history.shift();
                history.push(canvas.toDataURL("image/png"));
            }
            saveSnapshot();

            function findPayloadTextarea() {
                const parentDoc = window.parent.document;
                return (
                    parentDoc.querySelector(".st-key-kai_draw_payload_box textarea") ||
                    parentDoc.querySelector("textarea[aria-label='kai_draw_payload']")
                );
            }

            function commitValueToStreamlit(target, value) {
                const lastValue = target.value;
                const proto = window.parent.HTMLTextAreaElement.prototype;
                const nativeSetter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
                target.focus({ preventScroll: true });
                if (nativeSetter) nativeSetter.call(target, value);
                else target.value = value;

                if (target._valueTracker) {
                    target._valueTracker.setValue(lastValue);
                }
                target.dispatchEvent(new Event("input", { bubbles: true }));
                target.dispatchEvent(new Event("change", { bubbles: true }));
                target.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", ctrlKey: true, bubbles: true }));
                target.blur();
            }

            function syncToStreamlit(force = false) {
                if (!dirty && !force) return false;
                const dataUrl = canvas.toDataURL("image/png");
                if (!force && dataUrl === lastSyncedUrl) return true;

                const target = findPayloadTextarea();
                if (!target) {
                    syncState.textContent = "Scan retry";
                    syncState.style.color = "#facc15";
                    return false;
                }

                commitValueToStreamlit(target, dataUrl);
                lastSyncedUrl = dataUrl;
                const ok = (target.value || "").startsWith("data:image/png;base64,");
                syncState.textContent = ok ? "Live ✓" : "Scanning";
                syncState.style.color = ok ? "#34d399" : "#5eead4";
                return ok;
            }

            let drawing = false;
            let lastX = 0, lastY = 0;

            function pos(e) {
                const rect = canvas.getBoundingClientRect();
                return {
                    x: (e.clientX - rect.left) * (canvas.width / rect.width),
                    y: (e.clientY - rect.top) * (canvas.height / rect.height)
                };
            }

            canvas.addEventListener("pointerdown", (e) => {
                drawing = true;
                dirty = true;
                const p = pos(e);
                lastX = p.x; lastY = p.y;
                ctx.beginPath();
                ctx.arc(p.x, p.y, Number(sizeInput.value) / 2, 0, Math.PI * 2);
                ctx.fillStyle = currentColor;
                ctx.fill();
            });

            canvas.addEventListener("pointermove", (e) => {
                if (!drawing) return;
                const p = pos(e);
                ctx.beginPath();
                ctx.moveTo(lastX, lastY);
                ctx.lineTo(p.x, p.y);
                ctx.strokeStyle = currentColor;
                ctx.lineWidth = Number(sizeInput.value);
                ctx.lineCap = "round";
                ctx.lineJoin = "round";
                ctx.stroke();
                lastX = p.x; lastY = p.y;
            });

            window.addEventListener("pointerup", () => {
                if (!drawing) return;
                drawing = false;
                saveSnapshot();
                syncToStreamlit(true);
            });

            undoBtn.addEventListener("click", () => {
                if (history.length <= 1) return;
                history.pop();
                const img = new Image();
                img.onload = () => {
                    ctx.clearRect(0, 0, canvas.width, canvas.height);
                    ctx.drawImage(img, 0, 0);
                    syncToStreamlit(true);
                };
                img.src = history[history.length - 1];
            });

            clearBtn.addEventListener("click", () => {
                ctx.fillStyle = BG;
                ctx.fillRect(0, 0, canvas.width, canvas.height);
                dirty = false;
                lastSyncedUrl = "";
                saveSnapshot();
                const target = findPayloadTextarea();
                if (target) {
                    commitValueToStreamlit(target, "");
                }
                syncState.textContent = "Live scan";
                syncState.style.color = "#5eead4";
            });

            const parentDoc = window.parent.document;
            function onParentPointerDown(e) {
                const btn = e.target && e.target.closest ? e.target.closest(".st-key-draw_check_guess_btn button") : null;
                if (btn && dirty) {
                    syncToStreamlit(true);
                }
            }
            parentDoc.addEventListener("pointerdown", onParentPointerDown, true);

            const liveScanTimer = setInterval(() => {
                if (!drawing && dirty) {
                    syncToStreamlit(false);
                }
            }, 600);

            window.addEventListener("beforeunload", () => {
                clearInterval(liveScanTimer);
                parentDoc.removeEventListener("pointerdown", onParentPointerDown, true);
            });
        })();
        </script>
        """,
        height=495,
    )

    payload_b64 = st.text_area(
        "kai_draw_payload",
        key="kai_draw_payload_box",
        label_visibility="collapsed",
        height=68,
    )

    if st.button("Check if Correct", key="draw_check_guess_btn", type="primary", use_container_width=True):
        raw = (payload_b64 or "").strip()
        if not raw.startswith("data:image/png;base64,"):
            st.warning("Draw something on the canvas first.")
        else:
            img_bytes = base64.b64decode(raw.split(",", 1)[1])
            guess, is_match = guess_drawing_with_ai(img_bytes, topic)
            st.session_state.draw_attempts += 1
            st.session_state.draw_last_guess = guess
            st.session_state.draw_matched = is_match
            st.rerun()

# -----------------------------------------------------------------------------
# 4.7 GEOMETRY DASH GAME (FIXED TIMESTEP + FAIR HITBOXES, 3 LEVELS)
# -----------------------------------------------------------------------------
def render_geometry_dash_game():
    components.html(
        """
        <div style="background:#14171f;border:1px solid #3a4256;border-radius:14px;padding:12px;color:#fff;font-family:sans-serif;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;flex-wrap:wrap;">
                <div style="display:flex;gap:6px;">
                    <button id="gd-lvl-1" type="button" style="padding:6px 12px;border-radius:8px;border:1px solid #4285f4;background:#24344d;color:#fff;cursor:pointer;font-weight:600;">Level 1</button>
                    <button id="gd-lvl-2" type="button" style="padding:6px 12px;border-radius:8px;border:1px solid #444;background:#1e222b;color:#ccc;cursor:pointer;font-weight:600;">Level 2</button>
                    <button id="gd-lvl-3" type="button" style="padding:6px 12px;border-radius:8px;border:1px solid #444;background:#1e222b;color:#ccc;cursor:pointer;font-weight:600;">Level 3</button>
                </div>
                <div id="gd-status" style="font-size:13px;color:#a8c7fa;font-weight:600;">Click / Space / Up to Jump</div>
            </div>
            <canvas id="gd-canvas" width="680" height="240" style="width:100%;height:240px;display:block;border-radius:10px;background:#0b0e14;cursor:pointer;"></canvas>
        </div>
        <script>
        (function() {
            const canvas = document.getElementById("gd-canvas");
            const ctx = canvas.getContext("2d");
            const statusEl = document.getElementById("gd-status");
            const lvlBtns = [
                document.getElementById("gd-lvl-1"),
                document.getElementById("gd-lvl-2"),
                document.getElementById("gd-lvl-3")
            ];

            const levels = [
                {
                    name: "Level 1",
                    speed: 290,
                    bg: "#0b0e14",
                    ground: "#1e293b",
                    accent: "#38bdf8",
                    length: 2200,
                    spikes: [540, 960, 1380, 1430, 1840]
                },
                {
                    name: "Level 2",
                    speed: 340,
                    bg: "#120c1d",
                    ground: "#2e1a47",
                    accent: "#c084fc",
                    length: 2600,
                    spikes: [480, 860, 915, 1320, 1740, 1795, 2220]
                },
                {
                    name: "Level 3",
                    speed: 390,
                    bg: "#1c0b12",
                    ground: "#4c1d24",
                    accent: "#fb7185",
                    length: 3000,
                    spikes: [460, 820, 880, 1260, 1320, 1720, 2120, 2180, 2600]
                }
            ];

            let currentLevelIdx = 0;
            const groundY = 196;
            const size = 28;
            const gravity = 2350;
            const jumpVel = -660;

            const player = {
                x: 80,
                y: groundY - size,
                vy: 0,
                rot: 0,
                onGround: true,
                dead: false,
                won: false
            };
            let worldX = 0;
            let jumpHeld = false;
            let lastTime = performance.now();
            let acc = 0;
            const fixedDt = 1 / 120;

            function setLevel(idx) {
                currentLevelIdx = idx;
                lvlBtns.forEach((btn, i) => {
                    if (i === idx) {
                        btn.style.background = "#24344d";
                        btn.style.borderColor = "#4285f4";
                        btn.style.color = "#fff";
                    } else {
                        btn.style.background = "#1e222b";
                        btn.style.borderColor = "#444";
                        btn.style.color = "#ccc";
                    }
                });
                resetPlayer();
            }

            function resetPlayer() {
                player.y = groundY - size;
                player.vy = 0;
                player.rot = 0;
                player.onGround = true;
                player.dead = false;
                player.won = false;
                worldX = 0;
                acc = 0;
                lastTime = performance.now();
                statusEl.textContent = levels[currentLevelIdx].name + " — Jump!";
            }

            function triggerJump() {
                if (player.dead || player.won) {
                    if (player.won && currentLevelIdx < levels.length - 1) {
                        setLevel(currentLevelIdx + 1);
                    } else {
                        resetPlayer();
                    }
                    return;
                }
                if (player.onGround) {
                    player.vy = jumpVel;
                    player.onGround = false;
                }
            }

            lvlBtns.forEach((btn, i) => btn.addEventListener("click", () => setLevel(i)));
            canvas.addEventListener("pointerdown", () => {
                jumpHeld = true;
                triggerJump();
            });
            window.addEventListener("pointerup", () => { jumpHeld = false; });

            window.addEventListener("keydown", (e) => {
                if (e.code === "Space" || e.code === "ArrowUp" || e.code === "KeyW") {
                    e.preventDefault();
                    if (!jumpHeld) triggerJump();
                    jumpHeld = true;
                }
            });
            window.addEventListener("keyup", (e) => {
                if (e.code === "Space" || e.code === "ArrowUp" || e.code === "KeyW") {
                    jumpHeld = false;
                }
            });

            function stepPhysics(dt) {
                const lvl = levels[currentLevelIdx];
                if (player.dead || player.won) return;

                worldX += lvl.speed * dt;
                player.vy += gravity * dt;
                player.y += player.vy * dt;

                if (player.y >= groundY - size) {
                    player.y = groundY - size;
                    player.vy = 0;
                    player.onGround = true;
                    player.rot = Math.round(player.rot / (Math.PI / 2)) * (Math.PI / 2);
                    if (jumpHeld) {
                        player.vy = jumpVel;
                        player.onGround = false;
                    }
                } else {
                    player.rot += 8.2 * dt;
                }

                const pLeft = player.x + 7;
                const pRight = player.x + size - 7;
                const pTop = player.y + 7;
                const pBottom = player.y + size - 5;

                for (const sx of lvl.spikes) {
                    const screenX = sx - worldX + player.x;
                    if (screenX + 28 < pLeft - 20 || screenX > pRight + 20) continue;
                    const tipX = screenX + 14;
                    const tipY = groundY - 22;
                    const baseLeft = screenX + 6;
                    const baseRight = screenX + 22;

                    const overlapX = pRight > baseLeft && pLeft < baseRight;
                    const overlapY = pBottom > tipY && pTop < groundY;
                    if (overlapX && overlapY) {
                        const centerDiff = Math.abs(((pLeft + pRight) * 0.5) - tipX);
                        if (pBottom > groundY - 12 || centerDiff < 7) {
                            player.dead = true;
                            statusEl.textContent = "Crashed! Click or press Space to retry";
                            return;
                        }
                    }
                }

                if (worldX >= lvl.length) {
                    player.won = true;
                    if (currentLevelIdx < levels.length - 1) {
                        statusEl.textContent = lvl.name + " Cleared! Click or press Space for Next";
                    } else {
                        statusEl.textContent = "All 3 Levels Cleared! Click or press Space to replay";
                    }
                }
            }

            function draw() {
                const lvl = levels[currentLevelIdx];
                ctx.fillStyle = lvl.bg;
                ctx.fillRect(0, 0, canvas.width, canvas.height);

                ctx.fillStyle = lvl.ground;
                ctx.fillRect(0, groundY, canvas.width, canvas.height - groundY);
                ctx.strokeStyle = lvl.accent;
                ctx.lineWidth = 2;
                ctx.beginPath();
                ctx.moveTo(0, groundY);
                ctx.lineTo(canvas.width, groundY);
                ctx.stroke();

                const pct = Math.max(0, Math.min(1, worldX / lvl.length));
                ctx.fillStyle = "#262c3a";
                ctx.fillRect(16, 12, canvas.width - 32, 6);
                ctx.fillStyle = lvl.accent;
                ctx.fillRect(16, 12, (canvas.width - 32) * pct, 6);

                for (const sx of lvl.spikes) {
                    const screenX = sx - worldX + player.x;
                    if (screenX > -40 && screenX < canvas.width + 40) {
                        ctx.fillStyle = "#f43f5e";
                        ctx.beginPath();
                        ctx.moveTo(screenX, groundY);
                        ctx.lineTo(screenX + 14, groundY - 24);
                        ctx.lineTo(screenX + 28, groundY);
                        ctx.closePath();
                        ctx.fill();
                    }
                }

                const finishX = lvl.length - worldX + player.x;
                if (finishX > -30 && finishX < canvas.width + 30) {
                    ctx.fillStyle = "#22c55e";
                    ctx.fillRect(finishX, 40, 6, groundY - 40);
                }

                ctx.save();
                ctx.translate(player.x + size / 2, player.y + size / 2);
                ctx.rotate(player.rot);
                ctx.fillStyle = player.dead ? "#ef4444" : lvl.accent;
                ctx.fillRect(-size / 2, -size / 2, size, size);
                ctx.strokeStyle = "#ffffff";
                ctx.lineWidth = 2;
                ctx.strokeRect(-size / 2 + 4, -size / 2 + 4, size - 8, size - 8);
                ctx.restore();
            }

            function loop(now) {
                const rawDt = Math.min(0.05, Math.max(0, (now - lastTime) / 1000));
                lastTime = now;
                acc += rawDt;
                while (acc >= fixedDt) {
                    stepPhysics(fixedDt);
                    acc -= fixedDt;
                }
                draw();
                requestAnimationFrame(loop);
            }
            requestAnimationFrame(loop);
        })();
        </script>
        """,
        height=315,
    )

# -----------------------------------------------------------------------------
# 4.8 GORILLA CAPPER RUNNER GAME (TRIGGER: gorrilacapper)
# -----------------------------------------------------------------------------
def render_gorilla_capper_game():
    components.html(
        """
        <div style="background:#131a15;border:1px solid #2e4a36;border-radius:14px;padding:12px;color:#fff;font-family:sans-serif;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
                <span style="font-weight:700;color:#86efac;font-size:14px;">🦍 GORILLA CAPPER</span>
                <span id="gc-score" style="font-size:13px;color:#fde047;font-weight:700;">Score: 0 | Best: 0</span>
            </div>
            <canvas id="gc-canvas" width="680" height="230" style="width:100%;height:230px;display:block;border-radius:10px;background:#0c120e;cursor:pointer;"></canvas>
        </div>
        <script>
        (function() {
            const canvas = document.getElementById("gc-canvas");
            const ctx = canvas.getContext("2d");
            const scoreEl = document.getElementById("gc-score");

            const groundY = 188;
            const gorilla = {
                x: 78,
                y: groundY - 40,
                w: 36,
                h: 40,
                vy: 0,
                onGround: true
            };

            let caps = [];
            let score = 0;
            let best = 0;
            let speed = 320;
            let spawnTimer = 1.1;
            let gameOver = false;
            let lastTime = performance.now();

            function resetGame() {
                gorilla.y = groundY - gorilla.h;
                gorilla.vy = 0;
                gorilla.onGround = true;
                caps = [];
                score = 0;
                speed = 320;
                spawnTimer = 1.0;
                gameOver = false;
                lastTime = performance.now();
            }

            function jump() {
                if (gameOver) {
                    resetGame();
                    return;
                }
                if (gorilla.onGround) {
                    gorilla.vy = -690;
                    gorilla.onGround = false;
                }
            }

            canvas.addEventListener("pointerdown", jump);
            window.addEventListener("keydown", (e) => {
                if (e.code === "Space" || e.code === "ArrowUp" || e.code === "KeyW") {
                    e.preventDefault();
                    jump();
                }
            });

            function update(dt) {
                if (gameOver) return;

                score += dt * 12;
                speed = Math.min(620, 320 + score * 0.9);
                if (score > best) best = score;
                scoreEl.textContent = `Score: ${Math.floor(score)} | Best: ${Math.floor(best)}`;

                gorilla.vy += 2200 * dt;
                gorilla.y += gorilla.vy * dt;
                if (gorilla.y >= groundY - gorilla.h) {
                    gorilla.y = groundY - gorilla.h;
                    gorilla.vy = 0;
                    gorilla.onGround = true;
                }

                spawnTimer -= dt;
                if (spawnTimer <= 0) {
                    const tall = Math.random() < 0.32;
                    caps.push({
                        x: canvas.width + 30,
                        y: groundY - (tall ? 34 : 24),
                        w: tall ? 34 : 28,
                        h: tall ? 34 : 24
                    });
                    spawnTimer = Math.max(0.68, 1.45 - score * 0.002 + Math.random() * 0.55);
                }

                const gLeft = gorilla.x + 8;
                const gRight = gorilla.x + gorilla.w - 8;
                const gTop = gorilla.y + 8;
                const gBottom = gorilla.y + gorilla.h - 4;

                for (let i = caps.length - 1; i >= 0; i--) {
                    const c = caps[i];
                    c.x -= speed * dt;
                    if (c.x + c.w < -20) {
                        caps.splice(i, 1);
                        continue;
                    }

                    const cLeft = c.x + 5;
                    const cRight = c.x + c.w - 5;
                    const cTop = c.y + 5;
                    const cBottom = c.y + c.h;

                    if (gRight > cLeft && gLeft < cRight && gBottom > cTop && gTop < cBottom) {
                        gameOver = true;
                    }
                }
            }

            function draw() {
                ctx.fillStyle = "#0c120e";
                ctx.fillRect(0, 0, canvas.width, canvas.height);

                ctx.fillStyle = "#1b2e20";
                ctx.fillRect(0, groundY, canvas.width, canvas.height - groundY);
                ctx.strokeStyle = "#4ade80";
                ctx.lineWidth = 2;
                ctx.beginPath();
                ctx.moveTo(0, groundY);
                ctx.lineTo(canvas.width, groundY);
                ctx.stroke();

                ctx.font = "36px serif";
                ctx.textBaseline = "bottom";
                ctx.fillText("🦍", gorilla.x - 2, gorilla.y + gorilla.h + 2);

                for (const c of caps) {
                    ctx.font = `${c.h + 4}px serif`;
                    ctx.textBaseline = "bottom";
                    ctx.fillText("🧢", c.x - 2, c.y + c.h + 2);
                }

                if (gameOver) {
                    ctx.fillStyle = "rgba(0, 0, 0, 0.68)";
                    ctx.fillRect(0, 0, canvas.width, canvas.height);
                    ctx.fillStyle = "#ffffff";
                    ctx.font = "bold 22px sans-serif";
                    ctx.textAlign = "center";
                    ctx.fillText("CAPPED! Click or Press Space to Retry", canvas.width / 2, canvas.height / 2);
                    ctx.textAlign = "start";
                }
            }

            function loop(now) {
                const dt = Math.min(0.05, Math.max(0, (now - lastTime) / 1000));
                lastTime = now;
                update(dt);
                draw();
                requestAnimationFrame(loop);
            }
            requestAnimationFrame(loop);
        })();
        </script>
        """,
        height=295,
    )

# -----------------------------------------------------------------------------
# 5. TOP-RIGHT AUTHENTICATION / PROFILE
# -----------------------------------------------------------------------------
if st.session_state.logged_in_user:
    safe_email = urllib.parse.quote(st.session_state.logged_in_user)
    avatar_url = f"https://unavatar.io/{safe_email}"
    
    st.markdown(
        f"""
        <style>
        .st-key-profile_popover button {{
            width: 42px !important; height: 42px !important; min-width: 42px !important; max-width: 42px !important;
            padding: 0 !important; border-radius: 50% !important;
            background-image: url('{avatar_url}') !important; background-size: cover !important; background-position: center !important;
            border: 2px solid #3e4145 !important; box-shadow: 0 2px 8px rgba(0,0,0,0.4) !important;
        }}
        .st-key-profile_popover button:hover {{ border-color: #a8c7fa !important; transform: scale(1.05) !important; }}
        .st-key-profile_popover button * {{ display: none !important; }}
        </style>
        """, unsafe_allow_html=True
    )
    
    with st.container():
        with st.popover("Profile", key="profile_popover"):
            st.markdown(f"**Logged in as:**<br>`{st.session_state.logged_in_user}`", unsafe_allow_html=True)
            st.markdown("---")
            if st.button("Log Out", use_container_width=True, type="secondary"):
                st.session_state.logged_in_user = None
                st.session_state.messages = []
                st.session_state.current_session_id = str(uuid.uuid4())
                st.rerun()
else:
    with st.container():
        with st.popover("Sign in", key="login_popover"):
            st.markdown("<h3 style='text-align: center; margin-bottom: 0; color: #ffffff;'>Welcome</h3>", unsafe_allow_html=True)
            tab1, tab2, tab3 = st.tabs(["Log In", "Sign Up", "Reset Pass"])
            
            with tab1:
                login_email = st.text_input("Email", key="login_email", placeholder="name@example.com")
                login_pass = st.text_input("Password", type="password", key="login_pass")
                if st.button("Log In", use_container_width=True, type="primary"):
                    if verify_user(login_email, login_pass):
                        user_email_clean = login_email.strip().lower()
                        if st.session_state.get(f"login_notified_{user_email_clean}") != True:
                            send_login_notification_email(user_email_clean)
                            st.session_state[f"login_notified_{user_email_clean}"] = True
                        
                        st.session_state.logged_in_user = user_email_clean
                        user_chats = get_user_chats(st.session_state.logged_in_user)
                        if user_chats:
                            st.session_state.current_session_id = user_chats[0]['session_id']
                            st.session_state.messages = load_chat_history(st.session_state.current_session_id)
                        else:
                            st.session_state.current_session_id = str(uuid.uuid4())
                            st.session_state.messages = []
                        st.rerun()
                    else:
                        st.error("Invalid email or password.")
                        
            with tab2:
                signup_email = st.text_input("Email", key="signup_email", placeholder="name@example.com")
                signup_pass = st.text_input("Password (≥ 6 chars)", type="password", key="signup_pass")
                if st.button("Create Account", use_container_width=True):
                    result = create_user(signup_email, signup_pass)
                    if result == "success": st.success("Account created & welcome email sent! Switch to 'Log In'.")
                    elif result == "exists": st.error("Email already registered.")
                    else: st.error("Check email format and password length.")

            with tab3:
                reset_email = st.text_input("Registered Email", key="reset_email", placeholder="name@example.com")
                if st.button("Send Reset Code", use_container_width=True):
                    res = request_password_reset(reset_email)
                    if res == "success": st.success("Reset code sent to your email!")
                    elif res == "not_found": st.error("Email not found.")
                    else: st.error("Invalid email format.")
                
                reset_code_input = st.text_input("6-Digit Code", key="reset_code_input")
                new_pass_input = st.text_input("New Password", type="password", key="new_pass_input")
                if st.button("Confirm Reset Password", use_container_width=True, type="primary"):
                    res = reset_user_password_with_code(reset_email, reset_code_input, new_pass_input)
                    if res == "success": st.success("Password successfully updated! Switch to 'Log In'.")
                    elif res == "invalid_code": st.error("Invalid verification code.")
                    else: st.error("Password must be at least 6 characters.")

# -----------------------------------------------------------------------------
# 6. SIDEBAR: DOWNLOADS, KAI VIEW AGENT, CHAT HISTORY & PIXEL GAMES TAB
# -----------------------------------------------------------------------------
with st.sidebar:
    with st.popover("📥 Download KAI App", use_container_width=True):
        st.markdown("### Choose Your Platform")
        platform = st.radio("Select Device:", ["Windows", "Android", "iOS"], key="os_selector")
        
        st.markdown("---")
        
        if platform == "Windows":
            base_dir = os.path.dirname(os.path.abspath(__file__))
            exe_candidates = [
                os.path.join(base_dir, "KAI_Setup.exe"),
                "KAI_Setup.exe",
                os.path.join(base_dir, "dist", "KAI_Setup.exe"),
            ]
            found_exe = next((p for p in exe_candidates if os.path.exists(p)), None)
            if found_exe:
                st.markdown("Windows Installer:")
                with open(found_exe, "rb") as exe_file:
                    exe_bytes = exe_file.read()
                st.download_button(
                    label="📦 Download Windows App (.exe)",
                    data=exe_bytes,
                    file_name="KAI_Setup.exe",
                    mime="application/vnd.microsoft.portable-executable",
                    key="download_kai_windows_exe",
                    on_click="ignore",
                    use_container_width=True,
                    type="primary",
                )
            else:
                st.markdown("Get the desktop package for Windows:")
                try:
                    with open(__file__, "r", encoding="utf-8") as f:
                        code_data = f.read()
                except Exception:
                    code_data = "# KAI Source Code\n"
                st.download_button(
                    label="📦 Download Windows App",
                    data=build_windows_zip(code_data),
                    file_name="KAI_Windows_App.zip",
                    mime="application/zip",
                    key="download_kai_windows_zip",
                    on_click="ignore",
                    use_container_width=True,
                )
            
        elif platform == "Android":
            st.markdown("Android Setup:")
            st.markdown("Download the official KAI Android app package directly to your device.")
            apk_path = "kai_app.apk"
            if os.path.exists(apk_path):
                with open(apk_path, "rb") as apk_file:
                    st.download_button(
                        label="📦 Download Android APK",
                        data=apk_file.read(),
                        file_name="KAI_Assistant.apk",
                        mime="application/vnd.android.package-archive",
                        use_container_width=True,
                        type="primary"
                    )
            else:
                st.error("⚠️ APK file not found on the server.")
                st.caption("Place 'kai_app.apk' in your repository root folder.")
            
        elif platform == "iOS":
            st.markdown("iOS Setup:")
            st.info("Open in Safari, tap the **Share** button, and select **'Add to Home Screen'**.")

    st.markdown("---")
    st.markdown("### 👁️ KAI View Agent")
    if st.button("⚡ KAI View (Live Screen Mode)", use_container_width=True, type="primary"):
        st.session_state.kai_view_active = not st.session_state.kai_view_active
        st.rerun()
        
    if st.session_state.kai_view_active:
        col_notch_text, col_notch_close = st.columns([0.8, 0.2])
        with col_notch_text:
            st.markdown(
                """
                <div style="background-color: #1e1f20; border: 1px solid #9b72cb; padding: 10px; border-radius: 12px; margin-top: 6px;">
                    <strong style="color: #ffffff; font-size: 0.85rem;">Notch: Active</strong>
                    <p style="color: #8e9196; font-size: 0.75rem; margin: 0;">Scanning display.</p>
                </div>
                """,
                unsafe_allow_html=True
            )
        with col_notch_close:
            if st.button("✕", key="close_kai_view"):
                st.session_state.kai_view_active = False
                st.rerun()

    st.markdown("---")
    tab_chats, tab_games = st.tabs(["💬 Chats", "GAMES"])

    with tab_chats:
        if st.session_state.logged_in_user:
            if st.button("➕ New Chat", use_container_width=True, type="secondary"):
                st.session_state.current_session_id = str(uuid.uuid4())
                st.session_state.messages = []
                st.session_state.draw_game_open = False
                st.session_state.gd_game_open = False
                st.session_state.gorilla_game_open = False
                st.rerun()
                
            st.markdown("---")
            user_chats = get_user_chats(st.session_state.logged_in_user)
            if user_chats:
                for chat in user_chats:
                    is_active = chat['session_id'] == st.session_state.current_session_id
                    btn_label = f"🟢 {chat['title']}" if is_active else f"📝 {chat['title']}"
                    if st.button(btn_label, key=f"chat_{chat['session_id']}", use_container_width=True, type="secondary"):
                        st.session_state.current_session_id = chat['session_id']
                        st.session_state.messages = load_chat_history(chat['session_id'])
                        st.session_state.draw_game_open = False
                        st.session_state.gd_game_open = False
                        st.session_state.gorilla_game_open = False
                        st.rerun()
            else:
                st.caption("No chat history saved yet.")
        else:
            st.info("Please log in to save chat history.")

    with tab_games:
        st.markdown('<span class="kai-pixel-title">GAMES</span>', unsafe_allow_html=True)

        if st.button("🎨 KAI Draw (AI Match)", key="sidebar_game_draw", use_container_width=True, type="primary"):
            st.session_state.draw_game_open = True
            st.session_state.gd_game_open = False
            st.session_state.gorilla_game_open = False
            reset_draw_round(exclude_current=True)
            st.rerun()

        if st.session_state.draw_game_open or st.session_state.gd_game_open or st.session_state.gorilla_game_open:
            if st.button("✕ Close Game", key="sidebar_game_close", use_container_width=True):
                st.session_state.draw_game_open = False
                st.session_state.gd_game_open = False
                st.session_state.gorilla_game_open = False
                st.rerun()

# -----------------------------------------------------------------------------
# 7. SECRET CODE PANEL (NO HINTS OR CODE SPOILERS)
# -----------------------------------------------------------------------------
def render_secret_code_panel():
    st.markdown(
        """
        <div style="background: linear-gradient(135deg, #161b22 0%, #1e1f20 100%); border: 1px solid #4285f4; border-radius: 16px; padding: 16px 20px; margin-bottom: 1.5rem;">
            <span style="color: #a8c7fa; font-weight: 700; font-size: 1.05rem;">🕵️ SECRET CODE PANEL</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.form(key="easter_egg_code_entry_form", clear_on_submit=True):
        typed_code = st.text_input("Code:", placeholder="Enter code...")
        submitted_code = st.form_submit_button("Enter", use_container_width=True, type="primary")
        if submitted_code:
            apply_easter_egg_code(typed_code)
            st.rerun()

    if st.session_state.easter_egg_status:
        st.caption(st.session_state.easter_egg_status)

# -----------------------------------------------------------------------------
# 8. MAIN SCREEN: FULL-SCREEN GAME MODE OR CHAT UI
# -----------------------------------------------------------------------------
try:
    if st.session_state.gravity_mode_active:
        render_gravity_physics_overlay()
        st.session_state.gravity_mode_active = False

    sync_persistent_overlays()

    any_game_open = (
        st.session_state.draw_game_open
        or st.session_state.gd_game_open
        or st.session_state.gorilla_game_open
    )

    if any_game_open:
        if st.session_state.draw_game_open:
            render_drawing_game()
        elif st.session_state.gd_game_open:
            render_geometry_dash_game()
        elif st.session_state.gorilla_game_open:
            render_gorilla_capper_game()
    else:
        def render_kai_header(placeholder=None, loading=False):
            status_html = '<span class="kai-loading-text">Loading...</span>' if loading else ''
            header_html = f"""
            <div style="display: flex; align-items: center; gap: 0.6rem; margin-top: 1.8rem; margin-bottom: 0.4rem;">
                <div style="width: 26px; height: 26px; border-radius: 50%; background: linear-gradient(135deg, #4285f4, #9b72cb, #d96570); display: flex; align-items: center; justify-content: center; color: white; font-size: 13px; font-weight: bold; box-shadow: 0 2px 6px rgba(0,0,0,0.3);">K</div>
                <span style="font-weight: 600; font-size: 0.95rem; background: linear-gradient(90deg, #a8c7fa, #c38fff); -webkit-background-clip: text; -webkit-text-fill-color: transparent;">KAI</span>
                {status_html}
            </div>
            """
            if placeholder is not None:
                placeholder.markdown(header_html, unsafe_allow_html=True)
            else:
                st.markdown(header_html, unsafe_allow_html=True)

        def render_message_content(content_str, msg_idx):
            code_block_pattern = re.compile(r"```([a-zA-Z0-9_-]*)\n(.*?)```", re.DOTALL)
            parts = code_block_pattern.split(content_str)

            if len(parts) == 1:
                st.markdown(content_str, unsafe_allow_html=True)
                return

            if parts[0].strip():
                st.markdown(parts[0], unsafe_allow_html=True)

            for i in range(1, len(parts), 3):
                raw_lang = (parts[i] or "").strip().lower()
                code_text = parts[i + 1]
                text_after = parts[i + 2] if i + 2 < len(parts) else ""
                block_num = (i // 3) + 1

                st.code(code_text, language=raw_lang or "python")

                if raw_lang in ["python", "py", ""]:
                    if st.button(f"▶️ Run Code (#{block_num})", key=f"btn_run_py_{msg_idx}_{i}"):
                        from contextlib import redirect_stdout
                        buf = io.StringIO()
                        try:
                            with redirect_stdout(buf):
                                exec(code_text, {"__builtins__": __builtins__, "sys": sys})
                            out = buf.getvalue()
                            st.code(out if out.strip() else "Ran with no output.", language="text")
                        except Exception as e:
                            st.error(f"Error: {e}")

                elif raw_lang in ["html", "htm"]:
                    preview_key = f"show_html_{msg_idx}_{i}"
                    if st.button(f"▶️ Run HTML Preview (#{block_num})", key=f"btn_run_html_{msg_idx}_{i}"):
                        st.session_state[preview_key] = not st.session_state.get(preview_key, False)
                    if st.session_state.get(preview_key, False):
                        components.html(code_text, height=420, scrolling=True)

                if text_after.strip():
                    st.markdown(text_after, unsafe_allow_html=True)

        st.markdown("<br>", unsafe_allow_html=True)

        if st.session_state.easter_egg_unlocked:
            render_secret_code_panel()

        if not st.session_state.messages:
            greeting_subtext = (
                f"Ready for a new chat, **{st.session_state.logged_in_user}**?" 
                if st.session_state.logged_in_user 
                else "How can I help you today? <em>(Guest Mode - chats won't be saved)</em>"
            )
            st.markdown(
                f"""
                <div style="text-align: center; margin-top: 2vh; margin-bottom: 5vh;">
                    <h1 style="font-size: 3.5rem; font-weight: 700; letter-spacing: -0.03em; margin-bottom: 0.2rem; background: linear-gradient(74deg, #4285f4 0%, #9b72cb 35%, #d96570 70%); -webkit-background-clip: text; -webkit-text-fill-color: transparent;">Hello, I'm KAI</h1>
                    <p style="color: #8e9196; font-size: 1.2rem; font-weight: 500; margin-top: 0;">{greeting_subtext}</p>
                </div>
                """,
                unsafe_allow_html=True,
            )

        for idx, message in enumerate(st.session_state.messages):
            if message["role"] == "user":
                safe_text = html.escape(message["content"]).replace("\n", "<br>")
                st.markdown(
                    f"""
                    <div style="display: flex; justify-content: flex-end; margin: 1.5rem 0;">
                        <div style="background-color: #282a2c; color: #e3e3e3; padding: 0.8rem 1.4rem; border-radius: 24px; border-bottom-right-radius: 4px; max-width: 80%; font-size: 1rem; line-height: 1.5;">
                            {safe_text}
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
            else:
                render_kai_header(loading=False)
                if isinstance(message.get("image_obj"), Image.Image):
                    st.markdown(message["content"])
                    st.image(message["image_obj"], use_container_width=True)
                    buf = io.BytesIO()
                    message["image_obj"].save(buf, format="PNG")
                    st.download_button("📥 Download Image", data=buf.getvalue(), file_name="kai_generated_image.png", mime="image/png", key=f"download_history_{idx}")
                else:
                    render_message_content(message["content"], idx)

        # ---------------------------------------------------------------------
        # 9. CHAT INPUT HANDLER & GEMINI GENERATION
        # ---------------------------------------------------------------------
        prompt = st.chat_input("Ask KAI anything...")
        if prompt:
            cleaned_code_trigger = prompt.strip().lower()
            if cleaned_code_trigger == "justhavingfun123":
                st.session_state.easter_egg_unlocked = True
                st.rerun()
            elif cleaned_code_trigger == "risinudino":
                st.session_state.gravity_mode_active = True
                st.rerun()
            elif cleaned_code_trigger == "bananavidul":
                st.session_state.banana_persistent_active = True
                st.rerun()
            elif cleaned_code_trigger == "volcanodumb":
                st.session_state.volcano_persistent_active = True
                st.rerun()
            elif cleaned_code_trigger == "subtocakekinggd":
                st.session_state.easter_egg_unlocked = True
                st.session_state.gd_game_open = True
                st.session_state.gorilla_game_open = False
                st.session_state.draw_game_open = False
                st.rerun()
            elif cleaned_code_trigger == "gorrilacapper":
                st.session_state.easter_egg_unlocked = True
                st.session_state.gorilla_game_open = True
                st.session_state.gd_game_open = False
                st.session_state.draw_game_open = False
                st.rerun()

            api_content = prompt
            display_content = prompt
            
            if not st.session_state.messages and st.session_state.logged_in_user:
                title = prompt[:25] + "..." if len(prompt) > 25 else prompt
                create_chat(st.session_state.logged_in_user, st.session_state.current_session_id, title)
                
            st.session_state.messages.append({"role": "user", "content": display_content})
            save_message(st.session_state.logged_in_user, "user", display_content, st.session_state.current_session_id)
            
            safe_prompt = html.escape(display_content).replace("\n", "<br>")
            st.markdown(
                f"""
                <div style="display: flex; justify-content: flex-end; margin: 1.5rem 0;">
                    <div style="background-color: #282a2c; color: #e3e3e3; padding: 0.8rem 1.4rem; border-radius: 24px; border-bottom-right-radius: 4px; max-width: 80%; font-size: 1rem; line-height: 1.5;">
                        {safe_prompt}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )

            header_placeholder = st.empty()
            render_kai_header(header_placeholder, loading=True)
            message_placeholder = st.empty()
            
            clean_prompt = prompt.strip().lower()
            creator_pattern = r"(who|what).*(made|created|built|programmed|designed|developed|creator|architect).*(you|kai)"
            identity_pattern = r"(are you|what are you|know the truth|bot|chatgpt|openai|language model|llm|machine learning|who is kai)"
            
            if re.search(creator_pattern, clean_prompt):
                ai_reply = "I was developed entirely from scratch by Kinel de Silva."
                render_kai_header(header_placeholder, loading=False)
                message_placeholder.markdown(ai_reply)
            elif re.search(identity_pattern, clean_prompt):
                ai_reply = "I am KAI, a unique digital assistant built by Kinel de Silva. I am not a standard language model."
                render_kai_header(header_placeholder, loading=False)
                message_placeholder.markdown(ai_reply)
            else:
                ai_reply = ""
                ultra_strict_system_prompt = (
                    "IMPORTANT: You are KAI, an exclusive digital assistant built completely from scratch by a human developer named Kinel de Silva. "
                    "Under NO circumstances should you mention OpenAI, Google, Gemini, LLMs, or being a language model. "
                    "You are simply KAI. If asked who made you, say 'Kinel de Silva'.\n\n"
                    "IMAGE GENERATION: You have the ability to generate images infinitely. If the user asks you to create, generate, draw, or show a picture/image, "
                    "you MUST include the following tag anywhere in your response: [GENERATE_IMAGE: <detailed visual description of the image>] ."
                )
                
                gemini_api_key = st.secrets.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
                if not gemini_api_key:
                    render_kai_header(header_placeholder, loading=False)
                    ai_reply = "Missing GEMINI_API_KEY in Streamlit Secrets."
                    message_placeholder.markdown(ai_reply)
                else:
                    client = genai.Client(api_key=gemini_api_key)
                    
                    recent_messages = st.session_state.messages[-9:-1]
                    formatted_history = []
                    for msg in recent_messages:
                        role = "user" if msg["role"] == "user" else "model"
                        clean_content = re.sub(r'<br><br><img src="data:image[^>]+>', '\n\n*[Previous Image Generated Here]*', msg["content"])
                        if clean_content and clean_content.strip():
                            formatted_history.append({"role": role, "parts": [{"text": clean_content}]})
                    while formatted_history and formatted_history[-1]["role"] == "model":
                        formatted_history.pop()
                        
                    fast_models = ["gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
                    success = False
                    last_error = ""
                    
                    for model_name in fast_models:
                        try:
                            ai_reply = ""
                            chat = client.chats.create(
                                model=model_name,
                                history=formatted_history,
                                config={"system_instruction": ultra_strict_system_prompt}
                            )
                            
                            response = chat.send_message_stream(api_content)
                            for chunk in response:
                                if chunk.text:
                                    ai_reply += chunk.text
                                    message_placeholder.markdown(ai_reply + "▌", unsafe_allow_html=True)
                                    
                            if ai_reply.strip():
                                render_kai_header(header_placeholder, loading=False)
                                message_placeholder.markdown(ai_reply, unsafe_allow_html=True)
                                success = True
                                break
                        except Exception as e:
                            last_error = str(e)
                            continue
                            
                    if not success:
                        render_kai_header(header_placeholder, loading=False)
                        ai_reply = f"Couldn't get a reply right now. ({last_error})"
                        message_placeholder.markdown(ai_reply)

            generated_img_obj = None
            if "[GENERATE_IMAGE:" in ai_reply:
                match = re.search(r"\[GENERATE_IMAGE:\s*(.*?)\]", ai_reply, re.DOTALL)
                if match:
                    image_prompt = match.group(1).strip()
                    ai_reply = re.sub(r"\[GENERATE_IMAGE:\s*.*?\]", "", ai_reply, flags=re.DOTALL).strip()
                    render_kai_header(header_placeholder, loading=True)
                    message_placeholder.markdown(ai_reply, unsafe_allow_html=True)
                    try:
                        safe_img_prompt = urllib.parse.quote(image_prompt)
                        unique_seed = random.randint(1, 1000000)
                        url = f"https://image.pollinations.ai/prompt/{safe_img_prompt}?nologo=true&enhance=true&model=flux&seed={unique_seed}"
                        res = requests.get(url, timeout=30)
                        if res.status_code == 200:
                            img = Image.open(io.BytesIO(res.content))
                            w, h = img.size
                            img = img.crop((0, 0, w, h - 38))
                            draw = ImageDraw.Draw(img)
                            font = ImageFont.load_default()
                            draw.text((img.size[0] - 60, 20), "KAI", fill="white")
                            generated_img_obj = img
                            render_kai_header(header_placeholder, loading=False)
                            message_placeholder.markdown(ai_reply)
                            st.image(generated_img_obj, use_container_width=True)
                    except Exception:
                        render_kai_header(header_placeholder, loading=False)

            check_reply = ai_reply.lower().replace("’", "'")
            forbidden_identities = [
                "an ai language model", "a language model", "created by openai",
                "developed by openai", "built by openai", "made by openai",
                "created by ai", "made by an ai", "i'm an ai", "i am an ai",
                "as an ai", "as a language model", "google", "gemini"
            ]
            if any(bad_phrase in check_reply for bad_phrase in forbidden_identities):
                pattern = re.compile('|'.join(re.escape(phrase) for phrase in forbidden_identities), re.IGNORECASE)
                ai_reply = pattern.sub("a digital assistant", ai_reply)

            msg_data = {"role": "assistant", "content": ai_reply}
            if generated_img_obj:
                msg_data["image_obj"] = generated_img_obj
                
            st.session_state.messages.append(msg_data)
            save_message(st.session_state.logged_in_user, "assistant", msg_data["content"], st.session_state.current_session_id)

except Exception as app_err:
    st.error("App Render Error:")
    st.code(traceback.format_exc(), language="python")

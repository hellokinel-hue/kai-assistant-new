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
# 1.5 EMAIL SYSTEM (BREVO SMTP)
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
    return send_kai_email(
        to_email,
        "Welcome to KAI",
        f"<div style='background:#131314;color:#e3e3e3;padding:24px;border-radius:12px;font-family:sans-serif;'><h2>Welcome to KAI</h2><p>Account created for <code>{to_email}</code>.</p></div>"
    )

def send_login_notification_email(to_email):
    return send_kai_email(
        to_email,
        "KAI Login Alert",
        f"<div style='background:#131314;color:#e3e3e3;padding:24px;border-radius:12px;font-family:sans-serif;'><h3>New Login</h3><p>Signed in as <code>{to_email}</code>.</p></div>"
    )

def send_password_reset_email(to_email, reset_code):
    return send_kai_email(
        to_email,
        "KAI Password Reset Code",
        f"<div style='background:#131314;color:#e3e3e3;padding:24px;border-radius:12px;font-family:sans-serif;'><h3>Password Reset</h3><p>Code for <code>{to_email}</code>: <strong>{reset_code}</strong></p></div>"
    )

# -----------------------------------------------------------------------------
# 2. AUTH & CHAT STORAGE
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
    if result and result[1]:
        computed_hash, _ = hash_password(password, result[1])
        return result[0] == computed_hash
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
# 3. PAGE CONFIG, STATE & SIMPLE THEME
# -----------------------------------------------------------------------------
st.set_page_config(page_title="KAI", page_icon="K", layout="centered", initial_sidebar_state="expanded")

defaults = {
    "logged_in_user": None,
    "messages": [],
    "current_session_id": str(uuid.uuid4()),
    "easter_egg_unlocked": False,
    "gravity_mode_active": False,
    "banana_persistent_active": False,
    "volcano_persistent_active": False,
    "gd_game_open": False,
    "gorilla_game_open": False,
    "easter_egg_status": "",
}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v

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
        st.session_state.easter_egg_status = ""
        return True
    if code == "gorrilacapper":
        st.session_state.gorilla_game_open = True
        st.session_state.gd_game_open = False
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

st.markdown(
    """
    <style>
    html, body, .stApp, [data-testid="stAppViewContainer"], [data-testid="stSidebar"], [data-testid="stAppViewBlockContainer"], .main {
        background-color: #121316 !important;
        color: #e4e6eb !important;
        font-family: 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif !important;
    }
    [data-testid="stBottom"], [data-testid="stBottom"] > div, [data-testid="stBottom"] > div > div, [data-testid="stBottomBlockContainer"] {
        background: #121316 !important;
        background-color: #121316 !important;
    }
    #MainMenu, footer, [data-testid="stDecoration"], [data-testid="stStatusWidget"] {
        display: none !important;
    }
    [data-testid="stHeader"] { background: transparent !important; }
    .block-container { padding-top: 2rem !important; padding-bottom: 5.5rem !important; max-width: 720px !important; }

    button[data-testid="stBaseButton-primary"] {
        background: #3b82f6 !important;
        border: none !important;
        color: #ffffff !important;
        font-weight: 600 !important;
        border-radius: 10px !important;
    }
    button[data-testid="stBaseButton-primary"]:hover {
        background: #2563eb !important;
    }
    button[data-testid="stBaseButton-secondary"] {
        background: #1b1d22 !important;
        border: 1px solid #2b2f38 !important;
        color: #e4e6eb !important;
        border-radius: 10px !important;
    }
    button[data-testid="stBaseButton-secondary"]:hover {
        border-color: #4b5563 !important;
        background: #22252c !important;
    }
    [data-testid="stTextInput"] input {
        background-color: #181a1f !important;
        border: 1px solid #2d313a !important;
        color: #ffffff !important;
        border-radius: 8px !important;
    }
    [data-testid="stChatInput"] {
        background-color: #1b1d22 !important;
        border: 1px solid #2d313a !important;
        border-radius: 20px !important;
    }
    [data-testid="stChatInput"] * { background-color: transparent !important; color: #e4e6eb !important; }
    [data-testid="stSidebar"] { background-color: #121316 !important; border-right: 1px solid #23262e !important; }

    div[data-testid="stPopover"] button {
        background-color: #1b1d22 !important;
        color: #e4e6eb !important;
        border: 1px solid #2d313a !important;
        border-radius: 12px !important;
    }
    [data-testid="stPopoverBody"] {
        background-color: #15171b !important;
        border: 1px solid #2b2f38 !important;
        border-radius: 12px !important;
    }
    .st-key-profile_popover, .st-key-login_popover {
        position: fixed !important;
        top: 1rem !important;
        right: 1.25rem !important;
        z-index: 999999 !important;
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
            if (parentWin.__kaiStopGravity) parentWin.__kaiStopGravity();

            const closeBtn = parentDoc.createElement("button");
            closeBtn.id = "kai-gravity-close";
            closeBtn.type = "button";
            closeBtn.innerHTML = "✕";
            closeBtn.style.cssText = `
                position: fixed; top: 14px; right: 16px; z-index: 2147483647;
                width: 42px; height: 42px; border-radius: 50%;
                border: 2px solid #ef4444; background: #181a1f; color: #fff;
                font-size: 18px; font-weight: 700; cursor: pointer;
                display: flex; align-items: center; justify-content: center;
                box-shadow: 0 4px 14px rgba(0,0,0,0.65);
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
                    return rect.width >= 24 && rect.height >= 16 && rect.width < parentWin.innerWidth * 0.92 && rect.height < parentWin.innerHeight * 0.65;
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
                    el, origStyle,
                    x: rect.left, y: rect.top, w: rect.width, h: rect.height,
                    r: radius, mass,
                    vx: (Math.random() - 0.5) * 4.5,
                    vy: -2.0 - Math.random() * 3.0,
                    angle: 0, vAngle: (Math.random() - 0.5) * 0.05,
                    dragging: false, lastX: 0, lastY: 0, lastT: performance.now()
                };
            });

            let activeBody = null, offsetX = 0, offsetY = 0, rafId = null, stopped = false;

            function onPointerMove(e) {
                if (!activeBody || !activeBody.dragging) return;
                const now = performance.now();
                const dt = Math.max(8, now - activeBody.lastT);
                activeBody.vx = ((e.clientX - activeBody.lastX) / dt) * 16;
                activeBody.vy = ((e.clientY - activeBody.lastY) / dt) * 16;
                activeBody.x = e.clientX - offsetX;
                activeBody.y = e.clientY - offsetY;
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
                if (e.key === "x" || e.key === "X" || e.key === "Escape") stopGravity();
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
                for (const h of handlers) h.el.removeEventListener("pointerdown", h.fn);
                for (const b of bodies) {
                    if (b.origStyle) b.el.setAttribute("style", b.origStyle);
                    else b.el.removeAttribute("style");
                }
                if (closeBtn.parentNode) closeBtn.remove();
                if (parentWin.__kaiStopGravity === stopGravity) delete parentWin.__kaiStopGravity;
            }

            parentWin.__kaiStopGravity = stopGravity;
            closeBtn.addEventListener("pointerdown", (e) => { e.preventDefault(); e.stopPropagation(); stopGravity(); });
            closeBtn.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); stopGravity(); });

            function resolveCollisions() {
                const restitution = 0.78;
                for (let iter = 0; iter < 2; iter++) {
                    for (let i = 0; i < bodies.length; i++) {
                        for (let j = i + 1; j < bodies.length; j++) {
                            const a = bodies[i], b = bodies[j];
                            const dx = (b.x + b.w * 0.5) - (a.x + a.w * 0.5);
                            const dy = (b.y + b.h * 0.5) - (a.y + a.h * 0.5);
                            const dist = Math.hypot(dx, dy) || 0.001;
                            const minDist = a.r + b.r;
                            if (dist < minDist) {
                                const nx = dx / dist, ny = dy / dist, overlap = minDist - dist;
                                const invA = a.dragging ? 0 : 1 / a.mass;
                                const invB = b.dragging ? 0 : 1 / b.mass;
                                const invSum = invA + invB;
                                if (invSum === 0) continue;
                                if (!a.dragging) { a.x -= nx * overlap * (invA / invSum); a.y -= ny * overlap * (invA / invSum); }
                                if (!b.dragging) { b.x += nx * overlap * (invB / invSum); b.y += ny * overlap * (invB / invSum); }
                                if (iter === 0) {
                                    const vn = (b.vx - a.vx) * nx + (b.vy - a.vy) * ny;
                                    if (vn < 0) {
                                        const imp = (-(1 + restitution) * vn) / invSum;
                                        if (!a.dragging) { a.vx -= imp * nx * invA; a.vy -= imp * ny * invA; }
                                        if (!b.dragging) { b.vx += imp * nx * invB; b.vy += imp * ny * invB; }
                                    }
                                }
                            }
                        }
                    }
                }
            }

            function step() {
                if (stopped) return;
                const vw = parentWin.innerWidth, vh = parentWin.innerHeight;
                for (const b of bodies) {
                    if (!b.dragging) {
                        b.vy += 0.62; b.vx *= 0.992; b.vy *= 0.992;
                        b.x += b.vx; b.y += b.vy; b.angle += b.vAngle; b.vAngle *= 0.99;
                        if (b.y + b.h >= vh) { b.y = vh - b.h; b.vy = -b.vy * 0.68; b.vx *= 0.88; if (Math.abs(b.vy) < 1.1) b.vy = 0; }
                        if (b.y < 0) { b.y = 0; b.vy = -b.vy * 0.68; }
                        if (b.x + b.w >= vw) { b.x = vw - b.w; b.vx = -b.vx * 0.68; }
                        if (b.x < 0) { b.x = 0; b.vx = -b.vx * 0.68; }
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
            overlay.style.cssText = "position:fixed;inset:0;z-index:2147483640;pointer-events:none;overflow:hidden;";

            const closeBtn = parentDoc.createElement("button");
            closeBtn.id = "kai-banana-close";
            closeBtn.type = "button";
            closeBtn.innerHTML = "✕";
            closeBtn.style.cssText = `
                position: fixed; top: 14px; right: 68px; z-index: 2147483647;
                width: 42px; height: 42px; border-radius: 50%;
                border: 2px solid #facc15; background: #181a1f; color: #fff;
                font-size: 18px; font-weight: 700; cursor: pointer; pointer-events: auto;
                display: flex; align-items: center; justify-content: center;
                box-shadow: 0 4px 14px rgba(0,0,0,0.65);
            `;
            overlay.appendChild(closeBtn);
            parentDoc.body.appendChild(overlay);

            let stopped = false, rafId = null, spawnTimer = 0;
            const bananas = [];

            function spawnBanana() {
                const vw = parentWin.innerWidth;
                const el = parentDoc.createElement("div");
                const size = 28 + Math.random() * 20;
                el.textContent = "🍌";
                el.style.cssText = `position:fixed;left:0px;top:0px;font-size:${size}px;line-height:1;pointer-events:none;will-change:transform;`;
                overlay.appendChild(el);
                bananas.push({
                    el,
                    x: Math.random() * Math.max(40, vw - 40),
                    y: -45,
                    vy: 3.5 + Math.random() * 4.5,
                    vx: (Math.random() - 0.5) * 1.4,
                    angle: Math.random() * Math.PI * 2,
                    vAngle: (Math.random() - 0.5) * 0.14
                });
            }

            function onKeyDown(e) {
                if (e.key === "x" || e.key === "X") stopBananas();
            }

            function stopBananas() {
                if (stopped) return;
                stopped = true;
                if (rafId) cancelAnimationFrame(rafId);
                parentWin.removeEventListener("keydown", onKeyDown);
                if (overlay.parentNode) overlay.remove();
                if (parentWin.__kaiStopBananas === stopBananas) delete parentWin.__kaiStopBananas;
            }

            parentWin.__kaiStopBananas = stopBananas;
            parentWin.addEventListener("keydown", onKeyDown);
            closeBtn.addEventListener("pointerdown", (e) => { e.preventDefault(); e.stopPropagation(); stopBananas(); });
            closeBtn.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); stopBananas(); });

            spawnBanana();
            function step() {
                if (stopped) return;
                const vh = parentWin.innerHeight, vw = parentWin.innerWidth;
                spawnTimer += 1;
                if (spawnTimer % 18 === 0 && bananas.length < 40) spawnBanana();
                for (const b of bananas) {
                    b.y += b.vy; b.x += b.vx; b.angle += b.vAngle;
                    if (b.x < -40) b.x = vw + 20;
                    if (b.x > vw + 40) b.x = -20;
                    if (b.y > vh + 50) { b.y = -40; b.x = Math.random() * Math.max(40, vw - 40); }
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
                position: fixed; inset: 0; z-index: 2147483640; pointer-events: none; overflow: hidden;
                background: radial-gradient(circle at 50% 100%, rgba(255, 90, 0, 0.32), rgba(140, 15, 0, 0.16) 55%, rgba(255, 60, 0, 0.22) 100%);
                box-shadow: inset 0 0 85px rgba(255, 69, 0, 0.8), inset 0 -35px 100px rgba(255, 140, 0, 0.65);
            `;

            const canvas = parentDoc.createElement("canvas");
            canvas.style.cssText = "position:fixed;inset:0;width:100%;height:100%;pointer-events:none;";
            overlay.appendChild(canvas);

            const closeBtn = parentDoc.createElement("button");
            closeBtn.id = "kai-volcano-close";
            closeBtn.type = "button";
            closeBtn.innerHTML = "✕";
            closeBtn.style.cssText = `
                position: fixed; top: 14px; right: 120px; z-index: 2147483647;
                width: 42px; height: 42px; border-radius: 50%;
                border: 2px solid #f97316; background: #181a1f; color: #fff;
                font-size: 18px; font-weight: 700; cursor: pointer; pointer-events: auto;
                display: flex; align-items: center; justify-content: center;
                box-shadow: 0 4px 14px rgba(0,0,0,0.65);
            `;
            overlay.appendChild(closeBtn);
            parentDoc.body.appendChild(overlay);

            const ctx = canvas.getContext("2d");
            let stopped = false, rafId = null;

            function resize() {
                canvas.width = parentWin.innerWidth;
                canvas.height = parentWin.innerHeight;
            }
            resize();
            parentWin.addEventListener("resize", resize);

            const flames = [];
            function spawnFlame(fromBottom) {
                flames.push({
                    x: Math.random() * canvas.width,
                    y: fromBottom ? canvas.height + 15 : Math.random() * canvas.height,
                    vx: (Math.random() - 0.5) * 1.6,
                    vy: -(2.5 + Math.random() * 4.8),
                    size: 16 + Math.random() * 36,
                    life: 1,
                    decay: 0.01 + Math.random() * 0.012
                });
            }
            for (let i = 0; i < 80; i++) spawnFlame(false);

            function onKeyDown(e) {
                if (e.key === "x" || e.key === "X") stopBurn();
            }

            function stopBurn() {
                if (stopped) return;
                stopped = true;
                if (rafId) cancelAnimationFrame(rafId);
                parentWin.removeEventListener("resize", resize);
                parentWin.removeEventListener("keydown", onKeyDown);
                if (overlay.parentNode) overlay.remove();
                if (parentWin.__kaiStopVolcano === stopBurn) delete parentWin.__kaiStopVolcano;
            }

            parentWin.__kaiStopVolcano = stopBurn;
            parentWin.addEventListener("keydown", onKeyDown);
            closeBtn.addEventListener("pointerdown", (e) => { e.preventDefault(); e.stopPropagation(); stopBurn(); });
            closeBtn.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); stopBurn(); });

            function step() {
                if (stopped) return;
                const w = canvas.width, h = canvas.height;
                ctx.clearRect(0, 0, w, h);
                const lavaGrad = ctx.createLinearGradient(0, h - 120, 0, h);
                lavaGrad.addColorStop(0, "rgba(255, 69, 0, 0)");
                lavaGrad.addColorStop(1, "rgba(255, 165, 20, 0.75)");
                ctx.fillStyle = lavaGrad;
                ctx.fillRect(0, h - 120, w, 120);

                while (flames.length < 110) spawnFlame(true);
                ctx.globalCompositeOperation = "lighter";
                for (let i = flames.length - 1; i >= 0; i--) {
                    const p = flames[i];
                    p.x += p.vx; p.y += p.vy; p.life -= p.decay;
                    if (p.life <= 0 || p.y < -50) { flames.splice(i, 1); continue; }
                    const r = Math.max(4, p.size * p.life);
                    const grad = ctx.createRadialGradient(p.x, p.y, 1, p.x, p.y, r);
                    grad.addColorStop(0, `rgba(255, 240, 150, ${p.life * 0.85})`);
                    grad.addColorStop(0.5, `rgba(255, 100, 0, ${p.life * 0.7})`);
                    grad.addColorStop(1, "rgba(180, 15, 0, 0)");
                    ctx.fillStyle = grad;
                    ctx.beginPath();
                    ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
                    ctx.fill();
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
# 4.7 GEOMETRY DASH GAME (FIXED TIMESTEP + FAIR HITBOXES, 3 LEVELS)
# -----------------------------------------------------------------------------
def render_geometry_dash_game():
    components.html(
        """
        <div style="background:#151821;border:1px solid #2b303c;border-radius:12px;padding:10px;color:#fff;font-family:sans-serif;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;flex-wrap:wrap;">
                <div style="display:flex;gap:6px;">
                    <button id="gd-lvl-1" type="button" style="padding:5px 10px;border-radius:7px;border:1px solid #3b82f6;background:#1e3a8a;color:#fff;cursor:pointer;font-weight:600;">Level 1</button>
                    <button id="gd-lvl-2" type="button" style="padding:5px 10px;border-radius:7px;border:1px solid #374151;background:#1f2937;color:#d1d5db;cursor:pointer;font-weight:600;">Level 2</button>
                    <button id="gd-lvl-3" type="button" style="padding:5px 10px;border-radius:7px;border:1px solid #374151;background:#1f2937;color:#d1d5db;cursor:pointer;font-weight:600;">Level 3</button>
                </div>
                <div id="gd-status" style="font-size:12px;color:#93c5fd;font-weight:600;">Click / Space / Up to Jump</div>
            </div>
            <canvas id="gd-canvas" width="660" height="220" style="width:100%;height:220px;display:block;border-radius:8px;background:#0b0e14;cursor:pointer;"></canvas>
        </div>
        <script>
        (function() {
            const canvas = document.getElementById("gd-canvas");
            const ctx = canvas.getContext("2d");
            const statusEl = document.getElementById("gd-status");
            const lvlBtns = [document.getElementById("gd-lvl-1"), document.getElementById("gd-lvl-2"), document.getElementById("gd-lvl-3")];

            const levels = [
                { name: "Level 1", speed: 285, bg: "#0b0e14", ground: "#1e293b", accent: "#38bdf8", length: 2150, spikes: [540, 960, 1380, 1435, 1820] },
                { name: "Level 2", speed: 335, bg: "#120c1d", ground: "#2e1a47", accent: "#c084fc", length: 2550, spikes: [480, 860, 920, 1320, 1740, 1800, 2200] },
                { name: "Level 3", speed: 380, bg: "#1c0b12", ground: "#4c1d24", accent: "#fb7185", length: 2950, spikes: [460, 820, 885, 1260, 1325, 1720, 2120, 2185, 2580] }
            ];

            let currentLevelIdx = 0;
            const groundY = 180, size = 26, gravity = 2350, jumpVel = -650;
            const player = { x: 76, y: groundY - size, vy: 0, rot: 0, onGround: true, dead: false, won: false };
            let worldX = 0, jumpHeld = false, lastTime = performance.now(), acc = 0;
            const fixedDt = 1 / 120;

            function setLevel(idx) {
                currentLevelIdx = idx;
                lvlBtns.forEach((btn, i) => {
                    btn.style.background = i === idx ? "#1e3a8a" : "#1f2937";
                    btn.style.borderColor = i === idx ? "#3b82f6" : "#374151";
                    btn.style.color = i === idx ? "#fff" : "#d1d5db";
                });
                resetPlayer();
            }

            function resetPlayer() {
                player.y = groundY - size; player.vy = 0; player.rot = 0;
                player.onGround = true; player.dead = false; player.won = false;
                worldX = 0; acc = 0; lastTime = performance.now();
                statusEl.textContent = levels[currentLevelIdx].name + " — Jump!";
            }

            function triggerJump() {
                if (player.dead || player.won) {
                    if (player.won && currentLevelIdx < levels.length - 1) setLevel(currentLevelIdx + 1);
                    else resetPlayer();
                    return;
                }
                if (player.onGround) { player.vy = jumpVel; player.onGround = false; }
            }

            lvlBtns.forEach((btn, i) => btn.addEventListener("click", () => setLevel(i)));
            canvas.addEventListener("pointerdown", () => { jumpHeld = true; triggerJump(); });
            window.addEventListener("pointerup", () => { jumpHeld = false; });
            window.addEventListener("keydown", (e) => {
                if (e.code === "Space" || e.code === "ArrowUp" || e.code === "KeyW") {
                    e.preventDefault();
                    if (!jumpHeld) triggerJump();
                    jumpHeld = true;
                }
            });
            window.addEventListener("keyup", (e) => {
                if (e.code === "Space" || e.code === "ArrowUp" || e.code === "KeyW") jumpHeld = false;
            });

            function stepPhysics(dt) {
                const lvl = levels[currentLevelIdx];
                if (player.dead || player.won) return;
                worldX += lvl.speed * dt;
                player.vy += gravity * dt;
                player.y += player.vy * dt;
                if (player.y >= groundY - size) {
                    player.y = groundY - size; player.vy = 0; player.onGround = true;
                    player.rot = Math.round(player.rot / (Math.PI / 2)) * (Math.PI / 2);
                    if (jumpHeld) { player.vy = jumpVel; player.onGround = false; }
                } else {
                    player.rot += 8.2 * dt;
                }

                const pLeft = player.x + 7, pRight = player.x + size - 7;
                const pTop = player.y + 7, pBottom = player.y + size - 5;

                for (const sx of lvl.spikes) {
                    const screenX = sx - worldX + player.x;
                    if (screenX + 26 < pLeft - 20 || screenX > pRight + 20) continue;
                    const tipX = screenX + 13, tipY = groundY - 20;
                    if (pRight > screenX + 6 && pLeft < screenX + 20 && pBottom > tipY && pTop < groundY) {
                        if (pBottom > groundY - 11 || Math.abs((pLeft + pRight) * 0.5 - tipX) < 6) {
                            player.dead = true;
                            statusEl.textContent = "Crashed! Click or Space to retry";
                            return;
                        }
                    }
                }
                if (worldX >= lvl.length) {
                    player.won = true;
                    statusEl.textContent = currentLevelIdx < levels.length - 1 ? lvl.name + " Cleared! Click or Space for Next" : "All 3 Levels Cleared!";
                }
            }

            function draw() {
                const lvl = levels[currentLevelIdx];
                ctx.fillStyle = lvl.bg; ctx.fillRect(0, 0, canvas.width, canvas.height);
                ctx.fillStyle = lvl.ground; ctx.fillRect(0, groundY, canvas.width, canvas.height - groundY);
                ctx.strokeStyle = lvl.accent; ctx.lineWidth = 2;
                ctx.beginPath(); ctx.moveTo(0, groundY); ctx.lineTo(canvas.width, groundY); ctx.stroke();

                const pct = Math.max(0, Math.min(1, worldX / lvl.length));
                ctx.fillStyle = "#262c3a"; ctx.fillRect(14, 10, canvas.width - 28, 5);
                ctx.fillStyle = lvl.accent; ctx.fillRect(14, 10, (canvas.width - 28) * pct, 5);

                for (const sx of lvl.spikes) {
                    const screenX = sx - worldX + player.x;
                    if (screenX > -35 && screenX < canvas.width + 35) {
                        ctx.fillStyle = "#f43f5e";
                        ctx.beginPath();
                        ctx.moveTo(screenX, groundY);
                        ctx.lineTo(screenX + 13, groundY - 22);
                        ctx.lineTo(screenX + 26, groundY);
                        ctx.closePath();
                        ctx.fill();
                    }
                }

                const finishX = lvl.length - worldX + player.x;
                if (finishX > -25 && finishX < canvas.width + 25) {
                    ctx.fillStyle = "#22c55e"; ctx.fillRect(finishX, 36, 6, groundY - 36);
                }

                ctx.save();
                ctx.translate(player.x + size / 2, player.y + size / 2);
                ctx.rotate(player.rot);
                ctx.fillStyle = player.dead ? "#ef4444" : lvl.accent;
                ctx.fillRect(-size / 2, -size / 2, size, size);
                ctx.strokeStyle = "#fff"; ctx.lineWidth = 2;
                ctx.strokeRect(-size / 2 + 4, -size / 2 + 4, size - 8, size - 8);
                ctx.restore();
            }

            function loop(now) {
                const rawDt = Math.min(0.05, Math.max(0, (now - lastTime) / 1000));
                lastTime = now; acc += rawDt;
                while (acc >= fixedDt) { stepPhysics(fixedDt); acc -= fixedDt; }
                draw();
                requestAnimationFrame(loop);
            }
            requestAnimationFrame(loop);
        })();
        </script>
        """,
        height=280,
    )

# -----------------------------------------------------------------------------
# 4.8 GORILLA CAPPER RUNNER GAME (TRIGGER: gorrilacapper)
# -----------------------------------------------------------------------------
def render_gorilla_capper_game():
    components.html(
        """
        <div style="background:#141a16;border:1px solid #293d30;border-radius:12px;padding:10px;color:#fff;font-family:sans-serif;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
                <span style="font-weight:700;color:#86efac;font-size:13px;">🦍 Gorilla Capper</span>
                <span id="gc-score" style="font-size:12px;color:#fde047;font-weight:700;">Score: 0 | Best: 0</span>
            </div>
            <canvas id="gc-canvas" width="660" height="210" style="width:100%;height:210px;display:block;border-radius:8px;background:#0c120e;cursor:pointer;"></canvas>
        </div>
        <script>
        (function() {
            const canvas = document.getElementById("gc-canvas");
            const ctx = canvas.getContext("2d");
            const scoreEl = document.getElementById("gc-score");

            const groundY = 172;
            const gorilla = { x: 74, y: groundY - 38, w: 34, h: 38, vy: 0, onGround: true };
            let caps = [], score = 0, best = 0, speed = 315, spawnTimer = 1.0, gameOver = false, lastTime = performance.now();

            function resetGame() {
                gorilla.y = groundY - gorilla.h; gorilla.vy = 0; gorilla.onGround = true;
                caps = []; score = 0; speed = 315; spawnTimer = 1.0; gameOver = false; lastTime = performance.now();
            }

            function jump() {
                if (gameOver) { resetGame(); return; }
                if (gorilla.onGround) { gorilla.vy = -680; gorilla.onGround = false; }
            }

            canvas.addEventListener("pointerdown", jump);
            window.addEventListener("keydown", (e) => {
                if (e.code === "Space" || e.code === "ArrowUp" || e.code === "KeyW") { e.preventDefault(); jump(); }
            });

            function update(dt) {
                if (gameOver) return;
                score += dt * 12;
                speed = Math.min(600, 315 + score * 0.9);
                if (score > best) best = score;
                scoreEl.textContent = `Score: ${Math.floor(score)} | Best: ${Math.floor(best)}`;

                gorilla.vy += 2200 * dt; gorilla.y += gorilla.vy * dt;
                if (gorilla.y >= groundY - gorilla.h) { gorilla.y = groundY - gorilla.h; gorilla.vy = 0; gorilla.onGround = true; }

                spawnTimer -= dt;
                if (spawnTimer <= 0) {
                    const tall = Math.random() < 0.3;
                    caps.push({ x: canvas.width + 25, y: groundY - (tall ? 32 : 24), w: tall ? 32 : 26, h: tall ? 32 : 24 });
                    spawnTimer = Math.max(0.7, 1.4 - score * 0.002 + Math.random() * 0.5);
                }

                const gLeft = gorilla.x + 8, gRight = gorilla.x + gorilla.w - 8, gTop = gorilla.y + 8, gBottom = gorilla.y + gorilla.h - 4;
                for (let i = caps.length - 1; i >= 0; i--) {
                    const c = caps[i];
                    c.x -= speed * dt;
                    if (c.x + c.w < -20) { caps.splice(i, 1); continue; }
                    if (gRight > c.x + 5 && gLeft < c.x + c.w - 5 && gBottom > c.y + 5 && gTop < c.y + c.h) gameOver = true;
                }
            }

            function draw() {
                ctx.fillStyle = "#0c120e"; ctx.fillRect(0, 0, canvas.width, canvas.height);
                ctx.fillStyle = "#1b2e20"; ctx.fillRect(0, groundY, canvas.width, canvas.height - groundY);
                ctx.strokeStyle = "#4ade80"; ctx.lineWidth = 2;
                ctx.beginPath(); ctx.moveTo(0, groundY); ctx.lineTo(canvas.width, groundY); ctx.stroke();

                ctx.font = "34px serif"; ctx.textBaseline = "bottom";
                ctx.fillText("🦍", gorilla.x - 2, gorilla.y + gorilla.h + 2);
                for (const c of caps) {
                    ctx.font = `${c.h + 4}px serif`;
                    ctx.fillText("🧢", c.x - 2, c.y + c.h + 2);
                }

                if (gameOver) {
                    ctx.fillStyle = "rgba(0,0,0,0.68)"; ctx.fillRect(0, 0, canvas.width, canvas.height);
                    ctx.fillStyle = "#fff"; ctx.font = "bold 20px sans-serif"; ctx.textAlign = "center";
                    ctx.fillText("Capped! Click or Space to Retry", canvas.width / 2, canvas.height / 2);
                    ctx.textAlign = "start";
                }
            }

            function loop(now) {
                const dt = Math.min(0.05, Math.max(0, (now - lastTime) / 1000));
                lastTime = now; update(dt); draw();
                requestAnimationFrame(loop);
            }
            requestAnimationFrame(loop);
        })();
        </script>
        """,
        height=265,
    )

# -----------------------------------------------------------------------------
# 5. TOP-RIGHT AUTH / PROFILE
# -----------------------------------------------------------------------------
if st.session_state.logged_in_user:
    safe_email = urllib.parse.quote(st.session_state.logged_in_user)
    avatar_url = f"https://unavatar.io/{safe_email}"
    st.markdown(
        f"""
        <style>
        .st-key-profile_popover button {{
            width: 40px !important; height: 40px !important; min-width: 40px !important; max-width: 40px !important;
            padding: 0 !important; border-radius: 50% !important;
            background-image: url('{avatar_url}') !important; background-size: cover !important; background-position: center !important;
            border: 2px solid #374151 !important;
        }}
        .st-key-profile_popover button * {{ display: none !important; }}
        </style>
        """,
        unsafe_allow_html=True,
    )
    with st.popover("Profile", key="profile_popover"):
        st.markdown(f"**{st.session_state.logged_in_user}**")
        if st.button("Log Out", use_container_width=True, type="secondary"):
            st.session_state.logged_in_user = None
            st.session_state.messages = []
            st.session_state.current_session_id = str(uuid.uuid4())
            st.rerun()
else:
    with st.popover("Sign in", key="login_popover"):
        tab1, tab2, tab3 = st.tabs(["Log In", "Sign Up", "Reset"])
        with tab1:
            login_email = st.text_input("Email", key="login_email", placeholder="name@example.com")
            login_pass = st.text_input("Password", type="password", key="login_pass")
            if st.button("Log In", use_container_width=True, type="primary"):
                if verify_user(login_email, login_pass):
                    user_email_clean = login_email.strip().lower()
                    if not st.session_state.get(f"login_notified_{user_email_clean}"):
                        send_login_notification_email(user_email_clean)
                        st.session_state[f"login_notified_{user_email_clean}"] = True
                    st.session_state.logged_in_user = user_email_clean
                    user_chats = get_user_chats(user_email_clean)
                    if user_chats:
                        st.session_state.current_session_id = user_chats[0]["session_id"]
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
                res = create_user(signup_email, signup_pass)
                if res == "success": st.success("Account created.")
                elif res == "exists": st.error("Email already registered.")
                else: st.error("Invalid email or short password.")
        with tab3:
            reset_email = st.text_input("Email", key="reset_email", placeholder="name@example.com")
            if st.button("Send Code", use_container_width=True):
                res = request_password_reset(reset_email)
                if res == "success": st.success("Code sent.")
                elif res == "not_found": st.error("Email not found.")
                else: st.error("Invalid email.")
            reset_code_input = st.text_input("6-Digit Code", key="reset_code_input")
            new_pass_input = st.text_input("New Password", type="password", key="new_pass_input")
            if st.button("Reset Password", use_container_width=True, type="primary"):
                res = reset_user_password_with_code(reset_email, reset_code_input, new_pass_input)
                if res == "success": st.success("Password updated.")
                elif res == "invalid_code": st.error("Wrong code.")
                else: st.error("Password too short.")

# -----------------------------------------------------------------------------
# 6. SIMPLE SIDEBAR
# -----------------------------------------------------------------------------
with st.sidebar:
    with st.popover("Download KAI", use_container_width=True):
        platform = st.radio("Platform", ["Windows", "Android", "iOS"], key="os_selector")
        if platform == "Windows":
            zip_buffer = io.BytesIO()
            with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
                try:
                    with open(__file__, "r", encoding="utf-8") as f:
                        code_data = f.read()
                except Exception:
                    code_data = "# KAI Source Code"
                zip_file.writestr("kai.py", code_data)
                zip_file.writestr("Run_KAI.bat", "@echo off\npython -m streamlit run kai.py\npause\n")
            st.download_button("Download Windows ZIP", data=zip_buffer.getvalue(), file_name="KAI_Windows.zip", mime="application/zip", use_container_width=True)
        elif platform == "Android":
            apk_path = "kai_app.apk"
            if os.path.exists(apk_path):
                with open(apk_path, "rb") as apk_file:
                    st.download_button("Download APK", data=apk_file.read(), file_name="KAI_Assistant.apk", mime="application/vnd.android.package-archive", use_container_width=True, type="primary")
            else:
                st.caption("Place `kai_app.apk` in the app folder.")
        else:
            st.caption("Safari → Share → Add to Home Screen.")

    st.divider()
    st.markdown("**Chats**")
    if st.session_state.logged_in_user:
        if st.button("New Chat", use_container_width=True, type="secondary"):
            st.session_state.current_session_id = str(uuid.uuid4())
            st.session_state.messages = []
            st.rerun()
        for chat in get_user_chats(st.session_state.logged_in_user):
            prefix = "• " if chat["session_id"] == st.session_state.current_session_id else ""
            if st.button(f"{prefix}{chat['title']}", key=f"chat_{chat['session_id']}", use_container_width=True, type="secondary"):
                st.session_state.current_session_id = chat["session_id"]
                st.session_state.messages = load_chat_history(chat["session_id"])
                st.rerun()
    else:
        st.caption("Sign in to save chats.")

# -----------------------------------------------------------------------------
# 7. SECRET CODE PANEL
# -----------------------------------------------------------------------------
def render_secret_code_panel():
    st.markdown("<div style='background:#181a20;border:1px solid #2b303c;border-radius:12px;padding:12px 16px;margin-bottom:1rem;'><strong>Secret Panel</strong></div>", unsafe_allow_html=True)
    with st.form(key="easter_egg_code_entry_form", clear_on_submit=True):
        typed_code = st.text_input("Code", placeholder="Enter code...")
        if st.form_submit_button("Enter", use_container_width=True, type="primary"):
            apply_easter_egg_code(typed_code)
            st.rerun()
    if st.session_state.easter_egg_status:
        st.caption(st.session_state.easter_egg_status)
    if st.session_state.gd_game_open:
        render_geometry_dash_game()
    if st.session_state.gorilla_game_open:
        render_gorilla_capper_game()

# -----------------------------------------------------------------------------
# 8. MAIN CHAT & CODE RENDERER
# -----------------------------------------------------------------------------
try:
    if st.session_state.gravity_mode_active:
        render_gravity_physics_overlay()
        st.session_state.gravity_mode_active = False

    sync_persistent_overlays()

    def render_kai_header(placeholder=None, loading=False):
        loading_txt = " — Thinking..." if loading else ""
        html_str = f"<div style='margin-top:1.4rem;margin-bottom:0.3rem;font-weight:600;color:#93c5fd;'>KAI<span style='color:#6b7280;font-weight:400;'>{loading_txt}</span></div>"
        if placeholder is not None:
            placeholder.markdown(html_str, unsafe_allow_html=True)
        else:
            st.markdown(html_str, unsafe_allow_html=True)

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
                if st.button(f"Run #{block_num}", key=f"btn_run_py_{msg_idx}_{i}"):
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
                if st.button(f"Preview #{block_num}", key=f"btn_run_html_{msg_idx}_{i}"):
                    st.session_state[preview_key] = not st.session_state.get(preview_key, False)
                if st.session_state.get(preview_key, False):
                    components.html(code_text, height=400, scrolling=True)
            if text_after.strip():
                st.markdown(text_after, unsafe_allow_html=True)

    if st.session_state.easter_egg_unlocked:
        render_secret_code_panel()

    if not st.session_state.messages:
        sub = f"Signed in as **{st.session_state.logged_in_user}**" if st.session_state.logged_in_user else "Guest mode — chats are not saved"
        st.markdown(
            f"<div style='text-align:center;margin:2rem 0 3rem 0;'><h1 style='font-size:2.6rem;margin-bottom:0.25rem;color:#ffffff;'>KAI</h1><p style='color:#9ca3af;margin:0;'>{sub}</p></div>",
            unsafe_allow_html=True,
        )

    for idx, message in enumerate(st.session_state.messages):
        if message["role"] == "user":
            safe_text = html.escape(message["content"]).replace("\n", "<br>")
            st.markdown(
                f"<div style='display:flex;justify-content:flex-end;margin:1rem 0;'><div style='background:#22262f;color:#e4e6eb;padding:0.7rem 1.1rem;border-radius:16px;max-width:80%;'>{safe_text}</div></div>",
                unsafe_allow_html=True,
            )
        else:
            render_kai_header(loading=False)
            if isinstance(message.get("image_obj"), Image.Image):
                st.markdown(message["content"])
                st.image(message["image_obj"], use_container_width=True)
            else:
                render_message_content(message["content"], idx)

    # -------------------------------------------------------------------------
    # 9. CHAT INPUT & MODEL RESPONSE
    # -------------------------------------------------------------------------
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
            st.rerun()
        elif cleaned_code_trigger == "gorrilacapper":
            st.session_state.easter_egg_unlocked = True
            st.session_state.gorilla_game_open = True
            st.session_state.gd_game_open = False
            st.rerun()

        if not st.session_state.messages and st.session_state.logged_in_user:
            title = prompt[:25] + "..." if len(prompt) > 25 else prompt
            create_chat(st.session_state.logged_in_user, st.session_state.current_session_id, title)

        st.session_state.messages.append({"role": "user", "content": prompt})
        save_message(st.session_state.logged_in_user, "user", prompt, st.session_state.current_session_id)

        safe_prompt = html.escape(prompt).replace("\n", "<br>")
        st.markdown(
            f"<div style='display:flex;justify-content:flex-end;margin:1rem 0;'><div style='background:#22262f;color:#e4e6eb;padding:0.7rem 1.1rem;border-radius:16px;max-width:80%;'>{safe_prompt}</div></div>",
            unsafe_allow_html=True,
        )

        header_placeholder = st.empty()
        render_kai_header(header_placeholder, loading=True)
        message_placeholder = st.empty()

        clean_prompt = prompt.strip().lower()
        creator_pattern = r"(who|what).*(made|created|built|programmed|designed|developed|creator|architect).*(you|kai)"
        identity_pattern = r"(are you|what are you|know the truth|bot|chatgpt|openai|language model|llm|machine learning|who is kai)"

        if re.search(creator_pattern, clean_prompt):
            ai_reply = "I was developed by Kinel de Silva."
            render_kai_header(header_placeholder, loading=False)
            message_placeholder.markdown(ai_reply)
        elif re.search(identity_pattern, clean_prompt):
            ai_reply = "I am KAI, a digital assistant built by Kinel de Silva."
            render_kai_header(header_placeholder, loading=False)
            message_placeholder.markdown(ai_reply)
        else:
            ai_reply = ""
            ultra_strict_system_prompt = (
                "IMPORTANT: You are KAI, a digital assistant built by Kinel de Silva. "
                "Do not mention OpenAI, Google, Gemini, LLMs, or being a language model. "
                "If asked who made you, say 'Kinel de Silva'.\n\n"
                "IMAGE GENERATION: If asked to create, generate, draw, or show an image, include "
                "[GENERATE_IMAGE: <detailed visual description>] in your response."
            )
            gemini_api_key = st.secrets.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY")
            if not gemini_api_key:
                render_kai_header(header_placeholder, loading=False)
                ai_reply = "Missing GEMINI_API_KEY."
                message_placeholder.markdown(ai_reply)
            else:
                client = genai.Client(api_key=gemini_api_key)
                recent_messages = st.session_state.messages[-9:-1]
                formatted_history = []
                for msg in recent_messages:
                    role = "user" if msg["role"] == "user" else "model"
                    if msg.get("content") and msg["content"].strip():
                        formatted_history.append({"role": role, "parts": [{"text": msg["content"]}]})
                while formatted_history and formatted_history[-1]["role"] == "model":
                    formatted_history.pop()

                fast_models = ["gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
                success = False
                last_error = ""
                for model_name in fast_models:
                    try:
                        ai_reply = ""
                        chat = client.chats.create(model=model_name, history=formatted_history, config={"system_instruction": ultra_strict_system_prompt})
                        for chunk in chat.send_message_stream(prompt):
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
                        img = img.crop((0, 0, w, max(1, h - 38)))
                        draw = ImageDraw.Draw(img)
                        draw.text((max(10, img.size[0] - 60), 20), "KAI", fill="white")
                        generated_img_obj = img
                        render_kai_header(header_placeholder, loading=False)
                        message_placeholder.markdown(ai_reply)
                        st.image(generated_img_obj, use_container_width=True)
                except Exception:
                    render_kai_header(header_placeholder, loading=False)

        msg_data = {"role": "assistant", "content": ai_reply}
        if generated_img_obj:
            msg_data["image_obj"] = generated_img_obj
        st.session_state.messages.append(msg_data)
        save_message(st.session_state.logged_in_user, "assistant", msg_data["content"], st.session_state.current_session_id)

except Exception:
    st.error("App Render Error:")
    st.code(traceback.format_exc(), language="python")

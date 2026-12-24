#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Virtual Phone Important Documents & APK Transfer to Real Phone
==============================================================
File:  phone_transfer.py   (single file: Flask + SQLite backend, HTML, CSS, JavaScript)

FEATURES
  * Accounts: register / login / logout, PBKDF2 password hashing, signed sessions,
    unique usernames (case-insensitive), CSRF protection, brute-force throttling
  * Private uploads (own password per file) and Public uploads
  * Friends: search users, open profiles, add / remove friends
  * Fast parallel chunked uploads (4 parts at once, max 1 GB) with real progress and auto-retry
  * Files stored on local disk under random internal names, metadata in SQLite
  * Low RAM: files are streamed to disk, never loaded into memory

TERMUX SETUP (main Android phone)
  pkg update -y && pkg upgrade -y
  pkg install python cloudflared tmux -y
  pip install flask waitress
  mkdir -p ~/transfer && cd ~/transfer          # copy phone_transfer.py here
  termux-wake-lock
  python phone_transfer.py

WHAT HAPPENS WHEN YOU RUN IT
  1. First run only: it asks which PORT to use (8080, 5000, 8888 ... any free port from 1024 up)
     and remembers it.  Change it later with:   python phone_transfer.py --setup
     or one time:   python phone_transfer.py --port 9000
  2. It starts the web server on that port.  Then it asks  "Start Cloudflare tunnel? [Y/n]".
  3. It starts the Cloudflare Tunnel by itself and prints only the link:
         https://something.trycloudflare.com
     Open / paste that link on the Virtual Phone (or in your QR app).
     A NEW link is created every time you start the app, so copy the new one each session.
  4. Every request is shown live: time, request number, visitor IP, username, page, status
     and the number of unique visitors.  NEW VISITOR is printed for each new IP.

OPTIONS
  --setup        ask for the port again          --port N     use port N and remember it
  --no-tunnel    do not start Cloudflare         (or  NO_TUNNEL=1)
  Environment:   PORT=8080  HOST=127.0.0.1  NEXORA_DATA=/path/to/data  CREDIT_NAME="Name"  NO_COLOR=1
  Data (database, uploads, secret key, saved port) lives in ./nexora_data next to this file.
  Back it up by copying that folder.

Uploads are sent as 4-8 MB pieces, 4 at a time, so Cloudflare's per-request body limit is never hit
and 4G/5G connections stay busy instead of waiting for each piece.

"""

import os
import re
import sys
import signal
import socket
import subprocess
import collections
import time
import hmac
import json
import shutil
import sqlite3
import hashlib
import secrets
import threading
import mimetypes
import ssl
import getpass
import urllib.request

from flask import (Flask, g, request, session, jsonify, send_file, Response,
                   render_template_string)
from flask.sessions import SecureCookieSessionInterface
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash, check_password_hash

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
APP_NAME = "Virtual Phone Important Documents & APK Transfer to Real Phone"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _users_in(folder):
    """How many accounts the database inside `folder` has (0 if there is none)."""
    db_file = os.path.join(folder, "nexora.db")
    if not os.path.isfile(db_file):
        return 0
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db_file.replace("?", "%3f"), uri=True, timeout=5)
        try:
            return int(c.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        finally:
            c.close()
    except Exception:
        return 0


def _find_old_data(default):
    """Look for other nexora_data folders (from older runs) that already contain accounts."""
    found = set()
    for cand in (os.path.join(os.getcwd(), "nexora_data"), os.path.join(os.path.dirname(BASE_DIR), "nexora_data")):
        if os.path.isfile(os.path.join(cand, "nexora.db")):
            found.add(os.path.abspath(cand))
    home = os.path.expanduser("~")
    skip = {".cache", ".git", "node_modules", "__pycache__", ".npm", ".pip", ".gradle", ".local", "proc", "sys"}
    t0 = time.time()
    for root, dirs, files in os.walk(home):
        if time.time() - t0 > 5:
            break
        depth = root[len(home):].count(os.sep)
        dirs[:] = [d for d in dirs if d not in skip] if depth < 4 else []
        if "nexora.db" in files:
            found.add(os.path.abspath(root))
    found.discard(os.path.abspath(default))
    res = [(_users_in(f), f) for f in found]
    return sorted([r for r in res if r[0] > 0], reverse=True)


def _pick_data_dir():
    env = os.environ.get("NEXORA_DATA")
    if env:
        return os.path.abspath(env)
    default = os.path.join(BASE_DIR, "nexora_data")
    pointer = os.path.join(BASE_DIR, ".nexora_datadir")
    try:
        with open(pointer, "r") as fh:
            chosen = fh.read().strip()
        if chosen and os.path.isfile(os.path.join(chosen, "nexora.db")):
            return chosen
    except OSError:
        pass
    if _users_in(default) > 0 or not sys.stdin.isatty():
        return default
    old = _find_old_data(default)[:5]
    if not old:
        return default
    print()
    print("  Old accounts were found in another folder:")
    for n, (cnt, folder) in enumerate(old, 1):
        print("    %d) %s   (%d accounts)" % (n, folder, cnt))
    while True:
        try:
            raw = input("  Use it to keep the old accounts?  Enter = 1, number = choose, N = start fresh: ").strip().lower()
        except EOFError:
            return default
        if raw in ("", "y", "yes"):
            raw = "1"
        if raw in ("n", "no", "0"):
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(old):
            folder = old[int(raw) - 1][1]
            try:
                with open(pointer, "w") as fh:
                    fh.write(folder)
            except OSError:
                pass
            return folder
        print("  Type a number from the list, or N.")


DATA_DIR = _pick_data_dir()
FILES_DIR = os.path.join(DATA_DIR, "files")
TMP_DIR = os.path.join(DATA_DIR, "tmp")
DB_PATH = os.path.join(DATA_DIR, "nexora.db")
KEY_PATH = os.path.join(DATA_DIR, "secret.key")

MAX_FILE_SIZE = 1024 * 1024 * 1024         # 1 GB
MAX_CHUNK_SIZE = 16 * 1024 * 1024          # largest chunk the server accepts (Cloudflare allows 100 MB)
DEFAULT_CHUNK = 4 * 1024 * 1024
MIN_CHUNK = 256 * 1024
CREDIT_NAME = os.environ.get("CREDIT_NAME", "exe horizon")   # shown in the opening animation
ALLOWED_EXT = {"apk", "zip", "rar", "pdf", "png", "jpg", "jpeg", "txt"}
PBKDF2 = "pbkdf2:sha256:310000"
MIN_ACCOUNT_PW = 8
MIN_FILE_PW = 4
MAX_PW = 128
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,24}$")
SIGNATURES = {
    "apk": [b"PK\x03\x04"],
    "zip": [b"PK\x03\x04", b"PK\x05\x06"],
    "rar": [b"Rar!\x1a\x07"],
    "pdf": [b"%PDF"],
    "png": [b"\x89PNG\r\n\x1a\n"],
    "jpg": [b"\xff\xd8\xff"],
    "jpeg": [b"\xff\xd8\xff"],
}

for _d in (DATA_DIR, FILES_DIR, TMP_DIR):
    os.makedirs(_d, exist_ok=True)


def _load_secret():
    if os.path.exists(KEY_PATH):
        with open(KEY_PATH, "r") as fh:
            k = fh.read().strip()
            if len(k) >= 32:
                return k
    k = secrets.token_hex(32)
    with open(KEY_PATH, "w") as fh:
        fh.write(k)
    try:
        os.chmod(KEY_PATH, 0o600)
    except OSError:
        pass
    return k


SECRET_KEY = _load_secret()

app = Flask(__name__)
app.config.update(
    SECRET_KEY=SECRET_KEY,
    MAX_CONTENT_LENGTH=MAX_CHUNK_SIZE + 64 * 1024,
    SESSION_COOKIE_NAME="nexora_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
    JSON_SORT_KEYS=False,
)
# Trust Cloudflare Tunnel's forwarded headers (scheme / host / client ip)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


class _SessionInterface(SecureCookieSessionInterface):
    """Cookie is marked Secure automatically when the request came in over HTTPS
    (Cloudflare Tunnel), and stays usable on plain http://127.0.0.1 locally."""

    def get_cookie_secure(self, app):
        try:
            return request.is_secure
        except RuntimeError:
            return False


app.session_interface = _SessionInterface()
dl_serializer = URLSafeTimedSerializer(SECRET_KEY, salt="nexora-download")
ASSET_V = str(int(os.path.getmtime(os.path.abspath(__file__))))


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pw_hash TEXT NOT NULL,
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS files(
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    stored TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    visibility TEXT NOT NULL CHECK(visibility IN ('private','public')),
    pw_hash TEXT,
    downloads INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_owner ON files(owner_id);
CREATE INDEX IF NOT EXISTS idx_files_vis ON files(visibility, created);
CREATE TABLE IF NOT EXISTS uploads(
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    visibility TEXT NOT NULL,
    pw_hash TEXT,
    received INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL,
    updated INTEGER NOT NULL,
    chunk_size INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS upload_chunks(
    upload_id TEXT NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    PRIMARY KEY(upload_id, idx)
);
CREATE TABLE IF NOT EXISTS friends(
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    friend_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created INTEGER NOT NULL,
    PRIMARY KEY(user_id, friend_id)
);
"""


def init_db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    try:
        try:
            c.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        c.executescript(SCHEMA)
        cols = [r[1] for r in c.execute("PRAGMA table_info(uploads)")]
        if "chunk_size" not in cols:      # database created by an older version
            c.execute("ALTER TABLE uploads ADD COLUMN chunk_size INTEGER NOT NULL DEFAULT 0")
        c.commit()
    finally:
        c.close()


def db():
    if "db" not in g:
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA synchronous=NORMAL")
        g.db = c
    return g.db


@app.teardown_appcontext
def _close_db(_exc):
    c = g.pop("db", None)
    if c is not None:
        c.close()


_last_cleanup = [0.0]


def cleanup_stale_uploads(force=False):
    """Remove abandoned chunked uploads older than 24 hours."""
    now = time.time()
    if not force and now - _last_cleanup[0] < 3600:
        return
    _last_cleanup[0] = now
    c = sqlite3.connect(DB_PATH, timeout=30)
    try:
        c.execute("PRAGMA foreign_keys=ON")
        rows = c.execute("SELECT id FROM uploads WHERE updated < ?", (int(now) - 86400,)).fetchall()
        for (uid,) in rows:
            _rm(os.path.join(TMP_DIR, uid + ".part"))
        c.execute("DELETE FROM uploads WHERE updated < ?", (int(now) - 86400,))
        known = {r[0] for r in c.execute("SELECT id FROM uploads")}
        c.commit()
    finally:
        c.close()
    for fn in os.listdir(TMP_DIR):
        if fn.endswith(".part") and fn[:-5] not in known:
            _rm(os.path.join(TMP_DIR, fn))


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def json_err(msg, code=400, **extra):
    return jsonify(ok=False, error=msg, **extra), code


def fingerprint(pw_hash):
    return hashlib.sha256(pw_hash.encode()).hexdigest()[:16]


def current_user():
    if hasattr(g, "_user"):
        return g._user
    u = None
    uid = session.get("uid")
    if uid:
        r = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if r and session.get("fp") == fingerprint(r["pw_hash"]):
            u = r
        else:
            session.pop("uid", None)
            session.pop("fp", None)
    g._user = u
    return u


def login_required(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(*a, **kw):
        if not current_user():
            return json_err("Please log in first.", 401)
        return fn(*a, **kw)
    return wrapper


def start_session(user_row):
    session.clear()
    session["uid"] = user_row["id"]
    session["fp"] = fingerprint(user_row["pw_hash"])
    session["csrf"] = secrets.token_urlsafe(24)
    session.permanent = True


_rl = {}
_rl_lock = threading.Lock()


def rl_blocked(key, limit, window):
    now = time.time()
    with _rl_lock:
        if len(_rl) > 4000:
            for k in list(_rl.keys()):
                _rl[k] = [t for t in _rl[k] if now - t < 3600]
                if not _rl[k]:
                    del _rl[k]
        lst = [t for t in _rl.get(key, []) if now - t < window]
        _rl[key] = lst
        return len(lst) >= limit


def rl_hit(key):
    with _rl_lock:
        _rl.setdefault(key, []).append(time.time())


def clean_name(n):
    n = os.path.basename(str(n or "").replace("\\", "/"))
    n = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "_", n).strip(" .")
    if len(n) > 120:
        base, ext = os.path.splitext(n)
        n = base[: 120 - len(ext)] + ext
    return n


def ext_of(name):
    return os.path.splitext(name)[1].lower().lstrip(".")


def file_json(r, viewer_id, owner_name=None):
    return {
        "id": r["id"],
        "name": r["name"],
        "size": r["size"],
        "visibility": r["visibility"],
        "created": r["created"],
        "downloads": r["downloads"],
        "owner": owner_name if owner_name is not None else r["owner"],
        "mine": r["owner_id"] == viewer_id,
    }


def check_signature(path, ext):
    sigs = SIGNATURES.get(ext)
    if not sigs:
        return True
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    return any(head.startswith(s) for s in sigs)


def remove_stored(stored):
    _rm(os.path.join(FILES_DIR, stored))


# --------------------------------------------------------------------------- #
# Request hooks
# --------------------------------------------------------------------------- #
@app.before_request
def _guard():
    if request.path.startswith("/assets/"):
        return None
    cleanup_stale_uploads()
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
        session.permanent = True
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        tok = request.headers.get("X-CSRF-Token", "")
        if not tok or not hmac.compare_digest(tok, session.get("csrf", "")):
            return json_err("Security token missing or expired. Please reload the page.", 403)
    return None


@app.after_request
def _headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "same-origin"
    if not request.path.startswith("/assets/"):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


_spin = {"on": False}


def _logprint(text):
    if _spin["on"]:
        sys.stdout.write("\r\033[2K")
    print(text, flush=True)


_stats = {"total": 0, "ips": set()}
_stats_lock = threading.Lock()


def _client_ip():
    return request.headers.get("CF-Connecting-IP") or request.remote_addr or "?"


def _event_label(path, method, code):
    """Short text for the few requests worth showing. Everything else is counted but kept hidden."""
    ok = code < 400
    if method == "GET" and path == "/" and ok:
        return "opened the website"
    if method == "POST" and path == "/api/login":
        return "logged in" if ok else "FAILED login"
    if not ok:
        return None
    if method == "POST":
        if path == "/api/register":
            return "created an account"
        if path == "/api/logout":
            return "logged out"
        if path.startswith("/api/upload/") and path.endswith("/finish"):
            return "uploaded a file"
        if path == "/api/account/password":
            return "changed password"
        if path == "/api/account/delete":
            return "deleted their account"
        if path.startswith("/api/friends/"):
            return "added a friend"
    if method == "DELETE":
        if path.startswith("/api/files/"):
            return "deleted a file"
        if path.startswith("/api/friends/"):
            return "removed a friend"
    if method == "GET" and path.startswith("/download/") and code in (200, 206):
        rng = request.headers.get("Range", "")
        if not rng or rng.startswith("bytes=0-"):
            return "downloaded a file"
    return None


@app.after_request
def _log_request(resp):
    """Every request is counted, but only real events (visit, login, upload, download...) are printed."""
    try:
        if request.headers.get("X-Nexora-Probe"):
            return resp
        label = _event_label(request.path, request.method, resp.status_code)
        ip = _client_ip()
        with _stats_lock:
            _stats["total"] += 1
            total = _stats["total"]
            if label is None:
                return resp
            new_ip = ip not in _stats["ips"]
            _stats["ips"].add(ip)
            visitors = len(_stats["ips"])
        try:
            u = current_user()
            who = u["username"] if u else "guest"
        except Exception:
            who = "guest"
        stamp = time.strftime("%H:%M:%S")
        if new_ip:
            _logprint(bgreen("[%s] NEW VISITOR  %s" % (stamp, ip)))
        line = "[%s] %s  %s  %s   (visitors: %d, requests: %d)" % (stamp, ip, who, label, visitors, total)
        _logprint(red(line) if label.startswith("FAILED") else green(line))
    except Exception:
        pass
    return resp


@app.errorhandler(413)
def _too_big(_e):
    return json_err("Request too large.", 413)


@app.errorhandler(404)
def _nf(_e):
    if request.path.startswith("/api/") or request.path.startswith("/download/"):
        return json_err("Not found.", 404)
    return Response("Not found", 404, mimetype="text/plain")


@app.errorhandler(500)
def _ise(_e):
    return json_err("Internal server error.", 500)


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
HEAD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#04090a"><meta name="csrf" content="{{ csrf }}">
<title>Virtual Phone Important Documents &amp; APK Transfer to Real Phone</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%23061112'/%3E%3Cpath d='M8 24V8l16 16V8' fill='none' stroke='%2314d6c0' stroke-width='3' stroke-linejoin='round'/%3E%3C/svg%3E">
<link rel="stylesheet" href="/assets/app.css?v={{ v }}"></head>"""

SPLASH = """<div id="splash" class="splash" aria-label="Loading">
  <svg class="s-logo" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#061112"/><path class="draw" pathLength="1" d="M8 24V8l16 16V8" fill="none" stroke="#14d6c0" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round"/></svg>
  <div class="s-name">Virtual Phone</div>
  <div class="s-sub">Important Documents &amp; APK Transfer to Real Phone</div>
  <div class="s-credit">Developed by <b>{{ credit }}</b></div>
  <div class="s-bar"><i></i></div>
  <div class="s-status">Starting secure session...</div>
  <div class="s-skip">Tap to skip</div>
</div>"""

LOGO = """<svg class="logo" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#061112"/><path d="M8 24V8l16 16V8" fill="none" stroke="#14d6c0" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/></svg>"""

AUTH_PAGE = HEAD + """
<body data-page="auth">""" + SPLASH + """
<div class="auth-wrap">
  <div class="auth-card fade">
    <div class="brand big">""" + LOGO + """<div><b>Virtual Phone Important Documents &amp; APK Transfer</b><span>to Real Phone</span></div></div>
    <p class="tag">Send APK and other files from your Virtual Phone to your Real Phone. No Google Drive, no Telegram, no phone number.</p>
    <div class="tabs">
      <button class="tab on" data-tab="login" type="button">Login</button>
      <button class="tab" data-tab="reg" type="button">Create Account</button>
    </div>
    <form id="f-login" class="form" autocomplete="on" novalidate>
      <div class="field"><label for="l-user">Username</label><input class="inp" id="l-user" name="username" autocomplete="username" autocapitalize="off" spellcheck="false" required></div>
      <div class="field"><label for="l-pass">Password</label><div class="pw"><input class="inp" id="l-pass" type="password" autocomplete="current-password" required><button type="button" class="eye">Show</button></div></div>
      <div class="err" id="l-err"></div>
      <button class="btn block" type="submit">Login</button>
    </form>
    <form id="f-reg" class="form hidden" autocomplete="on" novalidate>
      <div class="field"><label for="r-user">Username</label><input class="inp" id="r-user" autocomplete="username" autocapitalize="off" spellcheck="false" maxlength="24" required><small>3-24 characters: letters, numbers, dot, dash, underscore.</small></div>
      <div class="field"><label for="r-pass">Password</label><div class="pw"><input class="inp" id="r-pass" type="password" autocomplete="new-password" required><button type="button" class="eye">Show</button></div><small>At least 8 characters.</small></div>
      <div class="field"><label for="r-pass2">Confirm Password</label><div class="pw"><input class="inp" id="r-pass2" type="password" autocomplete="new-password" required><button type="button" class="eye">Show</button></div></div>
      <div class="err" id="r-err"></div>
      <button class="btn block" type="submit">Create Account</button>
    </form>
  </div>
</div>
<div id="toasts" class="toasts"></div>
<script src="/assets/app.js?v={{ v }}"></script>
</body></html>"""

DASH_PAGE = HEAD + """
<body data-page="dash" data-user="{{ username }}">""" + SPLASH + """
<div class="app">
  <header class="top">
    <div class="brand">""" + LOGO + """<div><b>Virtual Phone Important Documents &amp; APK Transfer</b><span>to Real Phone</span></div></div>
    <div class="top-r">
      <button class="chip" id="me-chip" type="button" title="Account settings"><i>{{ username[0]|upper }}</i><span>{{ username }}</span></button>
      <button class="btn ghost sm" id="logout" type="button">Logout</button>
    </div>
  </header>
  <nav class="nav">
    <button data-v="private" type="button"><svg viewBox="0 0 24 24"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/></svg><span>Private Upload</span></button>
    <button data-v="public" type="button"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3.5 3 14.5 0 18M12 3c-3 3.5-3 14.5 0 18"/></svg><span>Public Upload</span></button>
    <button data-v="friends" type="button"><svg viewBox="0 0 24 24"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.5a3.5 3.5 0 0 1 0 7M18 14.5a6 6 0 0 1 3.5 5.5"/></svg><span>Friends</span></button>
    <button data-v="files" type="button"><svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg><span>My Files</span></button>
    <button data-v="settings" type="button"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3h0a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5h0a1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9v0a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg><span>Settings</span></button>
  </nav>
  <main id="view" class="view"></main>
</div>
<div id="toasts" class="toasts"></div>
<div id="modals"></div>
<script src="/assets/app.js?v={{ v }}"></script>
</body></html>"""


@app.route("/")
def index():
    u = current_user()
    csrf = session.get("csrf", "")
    if u:
        return render_template_string(DASH_PAGE, csrf=csrf, v=ASSET_V, username=u["username"], credit=CREDIT_NAME)
    return render_template_string(AUTH_PAGE, csrf=csrf, v=ASSET_V, credit=CREDIT_NAME)


@app.route("/assets/app.css")
def asset_css():
    r = Response(APP_CSS, mimetype="text/css")
    r.headers["Cache-Control"] = "public, max-age=86400"
    return r


@app.route("/assets/app.js")
def asset_js():
    r = Response(APP_JS, mimetype="application/javascript")
    r.headers["Cache-Control"] = "public, max-age=86400"
    return r


# --------------------------------------------------------------------------- #
# Accounts
# --------------------------------------------------------------------------- #
@app.route("/api/register", methods=["POST"])
def api_register():
    d = request.get_json(silent=True) or {}
    username = str(d.get("username", "")).strip()
    pw = str(d.get("password", ""))
    pw2 = str(d.get("confirm", ""))
    ip = request.remote_addr or "?"
    if rl_blocked("reg:" + ip, 10, 3600):
        return json_err("Too many accounts created from this connection. Try again later.", 429)
    if not USERNAME_RE.match(username):
        return json_err("Username must be 3-24 characters: letters, numbers, dot, dash or underscore.")
    if len(pw) < MIN_ACCOUNT_PW:
        return json_err("Password must be at least %d characters." % MIN_ACCOUNT_PW)
    if len(pw) > MAX_PW:
        return json_err("Password is too long.")
    if pw != pw2:
        return json_err("Passwords do not match.")
    try:
        cur = db().execute("INSERT INTO users(username,pw_hash,created) VALUES(?,?,?)",
                           (username, generate_password_hash(pw, method=PBKDF2), int(time.time())))
        db().commit()
    except sqlite3.IntegrityError:
        return json_err("That username is already taken.", 409)
    rl_hit("reg:" + ip)
    row = db().execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    start_session(row)
    return jsonify(ok=True)


_DUMMY_HASH = generate_password_hash("nexora-dummy-password", method=PBKDF2)


@app.route("/api/login", methods=["POST"])
def api_login():
    d = request.get_json(silent=True) or {}
    username = str(d.get("username", "")).strip()
    pw = str(d.get("password", ""))
    key = "login:%s:%s" % (request.remote_addr, username.lower())
    if rl_blocked(key, 8, 300):
        return json_err("Too many failed attempts. Wait a few minutes and try again.", 429)
    row = db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    ok = check_password_hash(row["pw_hash"] if row else _DUMMY_HASH, pw[:MAX_PW * 2])
    if not row or not ok:
        rl_hit(key)
        return json_err("Wrong username or password.", 401)
    start_session(row)
    return jsonify(ok=True)


@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify(ok=True)


@app.route("/api/me")
@login_required
def api_me():
    u = current_user()
    r = db().execute("SELECT COUNT(*) c, COALESCE(SUM(size),0) s FROM files WHERE owner_id=?", (u["id"],)).fetchone()
    return jsonify(ok=True, username=u["username"], created=u["created"], files=r["c"], bytes=r["s"])


@app.route("/api/account/password", methods=["POST"])
@login_required
def api_change_password():
    u = current_user()
    d = request.get_json(silent=True) or {}
    cur, new, conf = str(d.get("current", "")), str(d.get("new", "")), str(d.get("confirm", ""))
    key = "chpw:%s" % u["id"]
    if rl_blocked(key, 8, 300):
        return json_err("Too many attempts. Try again later.", 429)
    if not check_password_hash(u["pw_hash"], cur):
        rl_hit(key)
        return json_err("Current password is wrong.", 403)
    if len(new) < MIN_ACCOUNT_PW:
        return json_err("New password must be at least %d characters." % MIN_ACCOUNT_PW)
    if len(new) > MAX_PW:
        return json_err("New password is too long.")
    if new != conf:
        return json_err("New passwords do not match.")
    h = generate_password_hash(new, method=PBKDF2)
    db().execute("UPDATE users SET pw_hash=? WHERE id=?", (h, u["id"]))
    db().commit()
    row = db().execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
    start_session(row)
    return jsonify(ok=True)


@app.route("/api/account/delete", methods=["POST"])
@login_required
def api_delete_account():
    u = current_user()
    d = request.get_json(silent=True) or {}
    key = "delacc:%s" % u["id"]
    if rl_blocked(key, 5, 300):
        return json_err("Too many attempts. Try again later.", 429)
    if not check_password_hash(u["pw_hash"], str(d.get("password", ""))):
        rl_hit(key)
        return json_err("Password is wrong.", 403)
    for r in db().execute("SELECT stored FROM files WHERE owner_id=?", (u["id"],)).fetchall():
        remove_stored(r["stored"])
    for r in db().execute("SELECT id FROM uploads WHERE owner_id=?", (u["id"],)).fetchall():
        _rm(os.path.join(TMP_DIR, r["id"] + ".part"))
    db().execute("DELETE FROM users WHERE id=?", (u["id"],))
    db().commit()
    session.clear()
    return jsonify(ok=True)


# --------------------------------------------------------------------------- #
# Chunked upload  (parallel, idempotent, resumable chunks)
# --------------------------------------------------------------------------- #
def _total_chunks(size, cs):
    return (size + cs - 1) // cs


@app.route("/api/upload/init", methods=["POST"])
@login_required
def upload_init():
    u = current_user()
    d = request.get_json(silent=True) or {}
    name = clean_name(d.get("name"))
    vis = d.get("visibility")
    try:
        size = int(d.get("size"))
    except (TypeError, ValueError):
        return json_err("Invalid file size.")
    try:
        cs = int(d.get("chunk_size") or DEFAULT_CHUNK)
    except (TypeError, ValueError):
        cs = DEFAULT_CHUNK
    cs = max(MIN_CHUNK, min(cs, MAX_CHUNK_SIZE))
    if not name or ext_of(name) not in ALLOWED_EXT:
        return json_err("File type not allowed. Supported: APK, ZIP, RAR, PDF, PNG, JPG, TXT.")
    if size <= 0:
        return json_err("The file is empty.")
    if size > MAX_FILE_SIZE:
        return json_err("File is larger than 1 GB.")
    if vis not in ("private", "public"):
        return json_err("Invalid visibility.")
    pw_hash = None
    if vis == "private":
        pw = str(d.get("password", ""))
        if len(pw) < MIN_FILE_PW:
            return json_err("File password must be at least %d characters." % MIN_FILE_PW)
        if len(pw) > MAX_PW:
            return json_err("File password is too long.")
        pw_hash = generate_password_hash(pw, method=PBKDF2)
    try:
        free = shutil.disk_usage(DATA_DIR).free
    except OSError:
        free = MAX_FILE_SIZE * 10
    if free < size + 100 * 1024 * 1024:
        return json_err("Not enough free storage on the server phone.", 507)
    # keep at most 5 unfinished uploads per user
    old = db().execute("SELECT id FROM uploads WHERE owner_id=? ORDER BY updated DESC", (u["id"],)).fetchall()
    for r in old[4:]:
        _rm(os.path.join(TMP_DIR, r["id"] + ".part"))
        db().execute("DELETE FROM upload_chunks WHERE upload_id=?", (r["id"],))
        db().execute("DELETE FROM uploads WHERE id=?", (r["id"],))
    uid = secrets.token_hex(12)
    now = int(time.time())
    part = os.path.join(TMP_DIR, uid + ".part")
    try:
        with open(part, "wb") as fh:
            fh.truncate(size)            # sparse pre-allocation: chunks are written at their offsets
    except OSError:
        _rm(part)
        return json_err("Could not reserve storage for this file.", 507)
    db().execute("INSERT INTO uploads(id,owner_id,name,size,visibility,pw_hash,received,created,updated,chunk_size) "
                 "VALUES(?,?,?,?,?,?,0,?,?,?)", (uid, u["id"], name, size, vis, pw_hash, now, now, cs))
    db().commit()
    return jsonify(ok=True, id=uid, name=name, chunk_size=cs, total=_total_chunks(size, cs))


def _get_upload(uid):
    u = current_user()
    return db().execute("SELECT * FROM uploads WHERE id=? AND owner_id=?", (uid, u["id"])).fetchone()


@app.route("/api/upload/<uid>", methods=["GET"])
@login_required
def upload_status(uid):
    r = _get_upload(uid)
    if not r:
        return json_err("Upload session not found.", 404)
    have = [x["idx"] for x in db().execute(
        "SELECT idx FROM upload_chunks WHERE upload_id=? ORDER BY idx", (uid,)).fetchall()]
    cs = r["chunk_size"] or DEFAULT_CHUNK
    return jsonify(ok=True, size=r["size"], chunk_size=cs, total=_total_chunks(r["size"], cs), chunks=have)


@app.route("/api/upload/<uid>/chunk", methods=["POST"])
@login_required
def upload_chunk(uid):
    r = _get_upload(uid)
    if not r or not r["chunk_size"]:
        return json_err("Upload session not found. Please upload the file again.", 404)
    try:
        idx = int(request.args.get("i", ""))
    except ValueError:
        return json_err("Bad chunk index.")
    cs, size = r["chunk_size"], r["size"]
    total = _total_chunks(size, cs)
    if idx < 0 or idx >= total:
        return json_err("Chunk index out of range.")
    offset = idx * cs
    expect = min(cs, size - offset)
    clen = request.content_length
    if clen != expect:
        return json_err("Chunk size mismatch.", 400)
    path = os.path.join(TMP_DIR, uid + ".part")
    written = 0
    try:
        with open(path, "r+b") as fh:
            fh.seek(offset)
            stream = request.stream
            while written < expect:
                buf = stream.read(min(262144, expect - written))
                if not buf:
                    break
                fh.write(buf)
                written += len(buf)
    except OSError:
        return json_err("Could not write to storage.", 500)
    if written != expect:
        return json_err("Incomplete chunk received.", 400)
    c = db()
    c.execute("INSERT OR IGNORE INTO upload_chunks(upload_id, idx) VALUES(?,?)", (uid, idx))
    c.execute("UPDATE uploads SET updated=?, received=(SELECT COUNT(*) FROM upload_chunks WHERE upload_id=?) WHERE id=?",
              (int(time.time()), uid, uid))
    c.commit()
    got = c.execute("SELECT received FROM uploads WHERE id=?", (uid,)).fetchone()["received"]
    return jsonify(ok=True, idx=idx, received=got, total=total)


@app.route("/api/upload/<uid>/finish", methods=["POST"])
@login_required
def upload_finish(uid):
    u = current_user()
    r = _get_upload(uid)
    if not r:
        return json_err("Upload session not found.", 404)
    path = os.path.join(TMP_DIR, uid + ".part")
    cs = r["chunk_size"] or DEFAULT_CHUNK
    total = _total_chunks(r["size"], cs)
    got = db().execute("SELECT COUNT(*) c FROM upload_chunks WHERE upload_id=?", (uid,)).fetchone()["c"]
    if got != total or not os.path.exists(path) or os.path.getsize(path) != r["size"]:
        return json_err("Upload is incomplete (%d of %d parts)." % (got, total), 400)
    if not check_signature(path, ext_of(r["name"])):
        _rm(path)
        db().execute("DELETE FROM upload_chunks WHERE upload_id=?", (uid,))
        db().execute("DELETE FROM uploads WHERE id=?", (uid,))
        db().commit()
        return json_err("File content does not match its extension.")
    fid = secrets.token_urlsafe(9).replace("-", "a").replace("_", "b")
    stored = secrets.token_hex(16)
    os.replace(path, os.path.join(FILES_DIR, stored))
    try:
        db().execute("INSERT INTO files(id,owner_id,name,stored,size,visibility,pw_hash,downloads,created) VALUES(?,?,?,?,?,?,?,0,?)",
                     (fid, u["id"], r["name"], stored, r["size"], r["visibility"], r["pw_hash"], int(time.time())))
        db().execute("DELETE FROM upload_chunks WHERE upload_id=?", (uid,))
        db().execute("DELETE FROM uploads WHERE id=?", (uid,))
        db().commit()
    except sqlite3.Error:
        remove_stored(stored)
        return json_err("Database error while saving the file.", 500)
    row = db().execute("SELECT f.*, ? AS owner FROM files f WHERE id=?", (u["username"], fid)).fetchone()
    return jsonify(ok=True, file=file_json(row, u["id"]))


@app.route("/api/upload/<uid>", methods=["DELETE"])
@login_required
def upload_cancel(uid):
    r = _get_upload(uid)
    if r:
        _rm(os.path.join(TMP_DIR, uid + ".part"))
        db().execute("DELETE FROM upload_chunks WHERE upload_id=?", (uid,))
        db().execute("DELETE FROM uploads WHERE id=?", (uid,))
        db().commit()
    return jsonify(ok=True)


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
@app.route("/api/files/mine")
@login_required
def files_mine():
    u = current_user()
    rows = db().execute("SELECT f.*, ? AS owner FROM files f WHERE owner_id=? ORDER BY created DESC",
                        (u["username"], u["id"])).fetchall()
    return jsonify(ok=True, files=[file_json(r, u["id"]) for r in rows])


@app.route("/api/public")
@login_required
def files_public():
    u = current_user()
    try:
        offset = max(0, int(request.args.get("offset", 0)))
    except ValueError:
        offset = 0
    limit = 30
    rows = db().execute(
        "SELECT f.*, us.username AS owner FROM files f JOIN users us ON us.id=f.owner_id "
        "WHERE f.visibility='public' ORDER BY f.created DESC LIMIT ? OFFSET ?", (limit + 1, offset)).fetchall()
    more = len(rows) > limit
    return jsonify(ok=True, files=[file_json(r, u["id"]) for r in rows[:limit]], more=more, next=offset + limit)


@app.route("/api/files/<fid>/token", methods=["POST"])
@login_required
def file_token(fid):
    u = current_user()
    r = db().execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    if not r:
        return json_err("File not found.", 404)
    if r["visibility"] == "private" and r["owner_id"] != u["id"]:
        key = "fpw:%s:%s" % (u["id"], fid)
        if rl_blocked(key, 8, 300):
            return json_err("Too many wrong passwords. Try again in a few minutes.", 429)
        d = request.get_json(silent=True) or {}
        if not check_password_hash(r["pw_hash"] or "", str(d.get("password", ""))[:MAX_PW * 2]):
            rl_hit(key)
            return json_err("Wrong file password.", 403)
    tok = dl_serializer.dumps({"f": fid, "u": u["id"]})
    return jsonify(ok=True, url="/download/%s?t=%s" % (fid, tok))


@app.route("/download/<fid>")
def download(fid):
    u = current_user()
    if not u:
        return json_err("Please log in first.", 401)
    r = db().execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    if not r:
        return json_err("File not found.", 404)
    if r["visibility"] == "private" and r["owner_id"] != u["id"]:
        try:
            data = dl_serializer.loads(request.args.get("t", ""), max_age=300)
        except (BadSignature, SignatureExpired):
            return json_err("Password required or link expired.", 403)
        if data.get("f") != fid or data.get("u") != u["id"]:
            return json_err("Invalid download link.", 403)
    path = os.path.join(FILES_DIR, r["stored"])
    if not os.path.exists(path):
        return json_err("File is missing from storage.", 404)
    rng = request.headers.get("Range", "")
    if not rng or rng.startswith("bytes=0-"):
        db().execute("UPDATE files SET downloads=downloads+1 WHERE id=?", (fid,))
        db().commit()
    mime = "application/vnd.android.package-archive" if ext_of(r["name"]) == "apk" else (
        mimetypes.guess_type(r["name"])[0] or "application/octet-stream")
    resp = send_file(path, mimetype=mime, as_attachment=True, download_name=r["name"],
                     conditional=True, max_age=0)
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@app.route("/api/files/<fid>", methods=["DELETE"])
@login_required
def file_delete(fid):
    u = current_user()
    r = db().execute("SELECT * FROM files WHERE id=? AND owner_id=?", (fid, u["id"])).fetchone()
    if not r:
        return json_err("File not found.", 404)
    remove_stored(r["stored"])
    db().execute("DELETE FROM files WHERE id=?", (fid,))
    db().commit()
    return jsonify(ok=True)


# --------------------------------------------------------------------------- #
# Users & friends
# --------------------------------------------------------------------------- #
def _user_by_name(name):
    return db().execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()


@app.route("/api/users/search")
@login_required
def users_search():
    u = current_user()
    q = request.args.get("q", "").strip()[:24]
    if not q:
        return jsonify(ok=True, users=[])
    pat = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = db().execute(
        "SELECT us.id, us.username, "
        "(SELECT COUNT(*) FROM files WHERE owner_id=us.id AND visibility='public') AS pub, "
        "(SELECT COUNT(*) FROM files WHERE owner_id=us.id AND visibility='private') AS priv, "
        "EXISTS(SELECT 1 FROM friends WHERE user_id=? AND friend_id=us.id) AS isf "
        "FROM users us WHERE us.username LIKE ? ESCAPE '\\' AND us.id<>? ORDER BY us.username LIMIT 20",
        (u["id"], pat, u["id"])).fetchall()
    return jsonify(ok=True, users=[{"username": r["username"], "public": r["pub"], "private": r["priv"],
                                    "friend": bool(r["isf"])} for r in rows])


@app.route("/api/userlist")
@login_required
def users_all():
    """Every registered account (old and new), so they can be opened and added as friends."""
    u = current_user()
    rows = db().execute(
        "SELECT us.id, us.username, "
        "(SELECT COUNT(*) FROM files WHERE owner_id=us.id AND visibility='public') AS pub, "
        "(SELECT COUNT(*) FROM files WHERE owner_id=us.id AND visibility='private') AS priv, "
        "EXISTS(SELECT 1 FROM friends WHERE user_id=? AND friend_id=us.id) AS isf "
        "FROM users us WHERE us.id<>? ORDER BY us.username COLLATE NOCASE LIMIT 500",
        (u["id"], u["id"])).fetchall()
    return jsonify(ok=True, users=[{"username": r["username"], "public": r["pub"], "private": r["priv"],
                                    "friend": bool(r["isf"])} for r in rows])


@app.route("/api/friends")
@login_required
def friends_list():
    u = current_user()
    rows = db().execute(
        "SELECT us.id, us.username, "
        "(SELECT COUNT(*) FROM files WHERE owner_id=us.id AND visibility='public') AS pub, "
        "(SELECT COUNT(*) FROM files WHERE owner_id=us.id AND visibility='private') AS priv "
        "FROM friends fr JOIN users us ON us.id=fr.friend_id WHERE fr.user_id=? ORDER BY us.username",
        (u["id"],)).fetchall()
    return jsonify(ok=True, users=[{"username": r["username"], "public": r["pub"], "private": r["priv"],
                                    "friend": True} for r in rows])


@app.route("/api/friends/<username>", methods=["POST", "DELETE"])
@login_required
def friends_edit(username):
    u = current_user()
    t = _user_by_name(username)
    if not t:
        return json_err("User not found.", 404)
    if t["id"] == u["id"]:
        return json_err("You cannot add yourself.")
    if request.method == "POST":
        db().execute("INSERT OR IGNORE INTO friends(user_id,friend_id,created) VALUES(?,?,?)",
                     (u["id"], t["id"], int(time.time())))
    else:
        db().execute("DELETE FROM friends WHERE user_id=? AND friend_id=?", (u["id"], t["id"]))
    db().commit()
    return jsonify(ok=True, friend=request.method == "POST")


@app.route("/api/users/<username>")
@login_required
def user_profile(username):
    u = current_user()
    t = _user_by_name(username)
    if not t:
        return json_err("User not found.", 404)
    rows = db().execute("SELECT f.*, ? AS owner FROM files f WHERE owner_id=? ORDER BY created DESC",
                        (t["username"], t["id"])).fetchall()
    files = [file_json(r, u["id"]) for r in rows]
    isf = db().execute("SELECT 1 FROM friends WHERE user_id=? AND friend_id=?", (u["id"], t["id"])).fetchone()
    return jsonify(ok=True, username=t["username"], created=t["created"], me=t["id"] == u["id"],
                   friend=bool(isf),
                   private=[f for f in files if f["visibility"] == "private"],
                   public=[f for f in files if f["visibility"] == "public"])


# --------------------------------------------------------------------------- #
# Front-end assets (CSS)
# --------------------------------------------------------------------------- #
APP_CSS = r"""
:root{--bg:#04090a;--bg2:#081214;--card:#0b1719;--card2:#10262a;--line:#173436;--teal:#14d6c0;--teal2:#0ea898;
--dim:rgba(20,214,192,.12);--txt:#e6fbf8;--mut:#7fa7a5;--red:#ff5b6e;--warn:#ffc552;--ok:#35e0a1;--r:16px}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;padding:0}
body{min-height:100vh;color:var(--txt);font-family:system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;font-size:15px;line-height:1.45;
background:radial-gradient(900px 520px at 85% -10%,rgba(20,214,192,.11),transparent),radial-gradient(700px 420px at -10% 110%,rgba(20,214,192,.07),transparent),var(--bg);background-attachment:fixed}
a{color:var(--teal);text-decoration:none}a:hover{text-decoration:underline}
h1{font-size:22px;margin:4px 0 2px}h2{font-size:16px;margin:26px 0 10px;color:var(--teal)}h3{margin:0 0 6px}
.sub,.mut{color:var(--mut)}.sub{margin:0 0 16px}
.hidden{display:none!important}
.fade{animation:fade .35s ease both}@keyframes fade{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.brand{display:flex;align-items:center;gap:10px}.brand b{display:block;letter-spacing:.03em;font-size:13px;line-height:1.15}
.brand span{display:block;color:var(--teal);font-size:11px;letter-spacing:.3em;text-transform:uppercase;margin-top:3px}
.logo{width:36px;height:36px;border-radius:10px;box-shadow:0 0 18px rgba(20,214,192,.35)}
.brand.big{justify-content:center}.brand.big .logo{width:52px;height:52px}.brand.big b{font-size:20px;text-align:left}
/* auth */
.auth-wrap{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:18px}
.auth-card{width:100%;max-width:410px;background:linear-gradient(180deg,var(--card),var(--bg2));border:1px solid var(--line);border-radius:22px;padding:26px 22px;box-shadow:0 20px 60px rgba(0,0,0,.55),0 0 40px rgba(20,214,192,.06)}
.tag{text-align:center;color:var(--mut);margin:12px 0 18px}
.tabs{display:grid;grid-template-columns:1fr 1fr;background:var(--bg);border:1px solid var(--line);border-radius:12px;padding:4px;margin-bottom:16px}
.tab{background:none;border:0;color:var(--mut);padding:10px;border-radius:9px;font-weight:600;cursor:pointer;transition:.2s}
.tab.on{background:var(--dim);color:var(--teal);box-shadow:inset 0 0 0 1px rgba(20,214,192,.35)}
.form{animation:fade .3s ease both}
/* inputs */
.field{margin-bottom:14px}.field label{display:block;font-size:13px;color:var(--mut);margin-bottom:6px}
.field small,.form small{display:block;color:var(--mut);margin-top:5px;font-size:12px}
.inp{width:100%;background:var(--bg);border:1px solid var(--line);color:var(--txt);border-radius:12px;padding:12px 14px;font-size:15px;outline:none;transition:.2s}
.inp:focus{border-color:var(--teal);box-shadow:0 0 0 3px rgba(20,214,192,.15)}
.pw{position:relative}.pw .inp{padding-right:64px}
.eye{position:absolute;right:6px;top:50%;transform:translateY(-50%);background:none;border:0;color:var(--teal);font-size:12px;font-weight:600;padding:8px;cursor:pointer}
.err{color:var(--red);font-size:13px;min-height:18px;margin:2px 0 8px}
/* buttons */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;background:linear-gradient(180deg,var(--teal),var(--teal2));color:#021210;border:0;border-radius:12px;padding:12px 18px;font-weight:700;font-size:15px;cursor:pointer;transition:.18s;box-shadow:0 6px 20px rgba(20,214,192,.22)}
.btn:hover{filter:brightness(1.08);transform:translateY(-1px)}.btn:active{transform:none}
.btn:disabled{opacity:.45;cursor:not-allowed;transform:none;filter:none;box-shadow:none}
.btn.block{width:100%}.btn.sm{padding:8px 13px;font-size:13px;border-radius:10px}
.btn.ghost{background:transparent;color:var(--txt);border:1px solid var(--line);box-shadow:none}.btn.ghost:hover{border-color:var(--teal);color:var(--teal)}
.btn.danger{background:rgba(255,91,110,.12);color:var(--red);border:1px solid rgba(255,91,110,.4);box-shadow:none}
.btn.danger:hover{background:rgba(255,91,110,.22)}
/* layout */
.app{min-height:100vh}
.top{position:sticky;top:0;z-index:20;display:flex;align-items:center;justify-content:space-between;padding:10px 14px;padding-top:calc(10px + env(safe-area-inset-top));background:rgba(4,9,10,.85);backdrop-filter:blur(14px);border-bottom:1px solid var(--line)}
.top-r{display:flex;align-items:center;gap:8px}
.chip{display:flex;align-items:center;gap:8px;background:var(--card);border:1px solid var(--line);border-radius:999px;padding:4px 12px 4px 4px;color:var(--txt);cursor:pointer;max-width:150px}
.chip i{font-style:normal;width:26px;height:26px;border-radius:50%;background:var(--dim);color:var(--teal);display:flex;align-items:center;justify-content:center;font-weight:700}
.chip span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px}
@media(max-width:520px){.chip span{display:none}.chip{padding:4px}.brand b{font-size:11.5px}}
.nav{position:fixed;left:0;right:0;bottom:0;z-index:30;display:grid;grid-template-columns:repeat(5,1fr);background:rgba(7,16,18,.95);backdrop-filter:blur(14px);border-top:1px solid var(--line);padding-bottom:env(safe-area-inset-bottom)}
.nav button{background:none;border:0;color:var(--mut);padding:9px 2px 8px;display:flex;flex-direction:column;align-items:center;gap:3px;font-size:10.5px;cursor:pointer;transition:.2s}
.nav svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.nav button.on{color:var(--teal)}.nav button.on svg{filter:drop-shadow(0 0 6px rgba(20,214,192,.7))}
.view{padding:16px 14px 100px;max-width:860px;margin:0 auto}
@media(min-width:900px){
 .nav{top:62px;bottom:0;right:auto;width:210px;grid-template-columns:1fr;align-content:start;gap:4px;padding:16px 10px;border-top:0;border-right:1px solid var(--line)}
 .nav button{flex-direction:row;gap:12px;font-size:14px;padding:12px 14px;border-radius:12px;justify-content:flex-start}
 .nav button.on{background:var(--dim)}
 .view{margin-left:230px;margin-right:auto;padding-bottom:40px;max-width:900px}
 .top{padding-left:24px;padding-right:24px}.chip{max-width:220px}
}
/* cards */
.card{background:linear-gradient(180deg,var(--card),var(--bg2));border:1px solid var(--line);border-radius:var(--r);padding:16px;margin-bottom:12px}
.list{display:flex;flex-direction:column;gap:10px}
.empty{color:var(--mut);text-align:center;padding:26px 12px;border:1px dashed var(--line);border-radius:var(--r)}
.skel{height:64px;border-radius:var(--r);background:linear-gradient(90deg,var(--card),var(--card2),var(--card));background-size:200% 100%;animation:sk 1.2s infinite}
@keyframes sk{to{background-position:-200% 0}}
.drop{display:flex;flex-direction:column;align-items:center;gap:4px;text-align:center;padding:26px 14px;border:2px dashed var(--line);border-radius:var(--r);cursor:pointer;transition:.2s;background:var(--bg)}
.drop:hover,.drop.over{border-color:var(--teal);background:var(--dim)}
.drop-ic{font-size:26px;color:var(--teal)}.drop small{color:var(--mut)}
.sel{display:flex;align-items:center;justify-content:space-between;gap:10px;background:var(--dim);border:1px solid rgba(20,214,192,.3);border-radius:12px;padding:10px 12px;margin:12px 0;animation:fade .25s ease both}
.sel b{word-break:break-all}.sel button{background:none;border:0;color:var(--red);cursor:pointer;font-size:13px}
/* file rows */
.frow{display:flex;align-items:center;gap:12px;background:linear-gradient(180deg,var(--card),var(--bg2));border:1px solid var(--line);border-radius:14px;padding:12px;animation:fade .3s ease both;flex-wrap:wrap}
.ficon{width:44px;height:44px;border-radius:12px;background:var(--dim);color:var(--teal);display:flex;align-items:center;justify-content:center;font-weight:800;font-size:11px;letter-spacing:.04em;flex:none}
.finfo{flex:1;min-width:150px}.fname{font-weight:600;word-break:break-all}
.fmeta{color:var(--mut);font-size:12.5px;margin-top:3px}
.facts{display:flex;gap:8px;flex:none}
@media(max-width:520px){.facts{width:100%}.facts .btn{flex:1}}
.badge{display:inline-block;font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;margin-right:4px;text-transform:uppercase;letter-spacing:.04em}
.badge.private{background:rgba(255,197,82,.13);color:var(--warn)}.badge.public{background:rgba(53,224,161,.13);color:var(--ok)}
/* tasks */
.task{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px;animation:fade .3s ease both}
.t-top,.t-meta{display:flex;justify-content:space-between;gap:10px;align-items:center}
.t-name{font-weight:600;word-break:break-all}.t-meta{color:var(--mut);font-size:12.5px;margin:6px 0 8px}
.t-state.ok{color:var(--ok)}.t-state.bad{color:var(--red)}
.bar{height:8px;background:var(--bg);border-radius:99px;overflow:hidden;border:1px solid var(--line)}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--teal2),var(--teal));border-radius:99px;transition:width .15s linear;box-shadow:0 0 10px rgba(20,214,192,.6)}
.bar.bad i{background:var(--red);box-shadow:none}
.t-act{margin-top:8px;text-align:right}
/* users */
.urow{display:flex;align-items:center;gap:12px;background:linear-gradient(180deg,var(--card),var(--bg2));border:1px solid var(--line);border-radius:14px;padding:10px 12px;animation:fade .3s ease both}
.av{width:42px;height:42px;border-radius:50%;background:var(--dim);color:var(--teal);display:flex;align-items:center;justify-content:center;font-weight:800;font-size:18px;flex:none}
.uinfo{flex:1;min-width:0}.uname{font-weight:700;background:none;border:0;color:var(--txt);padding:0;font-size:15px;cursor:pointer;text-align:left}
.uname:hover{color:var(--teal)}.usub{color:var(--mut);font-size:12.5px}
.phead{display:flex;align-items:center;gap:14px;margin-bottom:6px;flex-wrap:wrap}.phead .av{width:58px;height:58px;font-size:26px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:12px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px;text-align:center}.stat b{display:block;font-size:20px;color:var(--teal)}.stat span{color:var(--mut);font-size:12px}
.danger-zone{border-color:rgba(255,91,110,.35)}
.row{display:flex;gap:10px;justify-content:flex-end;margin-top:14px}
/* toasts & modal */
.toasts{position:fixed;z-index:100;top:12px;left:50%;transform:translateX(-50%);display:flex;flex-direction:column;gap:8px;width:min(92vw,380px);pointer-events:none}
.toast{pointer-events:auto;background:var(--card2);border:1px solid var(--line);border-left:4px solid var(--teal);border-radius:12px;padding:12px 14px;box-shadow:0 10px 30px rgba(0,0,0,.5);animation:tin .3s ease both}
.toast.ok{border-left-color:var(--ok)}.toast.err{border-left-color:var(--red)}.toast.out{animation:tout .3s ease both}
@keyframes tin{from{opacity:0;transform:translateY(-14px)}to{opacity:1;transform:none}}@keyframes tout{to{opacity:0;transform:translateY(-14px)}}
.intro{position:fixed;inset:0;z-index:200;overflow-y:auto;display:flex;align-items:center;justify-content:center;padding:18px;
background:radial-gradient(800px 500px at 80% -10%,rgba(20,214,192,.16),transparent),radial-gradient(600px 400px at -10% 110%,rgba(20,214,192,.10),transparent),var(--bg);animation:fadeo .35s ease both}
.intro.out{animation:tout .3s ease both}
.intro-card{width:100%;max-width:460px;margin:auto;text-align:center;animation:fade .5s ease both}
.intro-card .logo{width:64px;height:64px;margin-bottom:10px}
.intro-card h1{font-size:26px;margin:6px 0 4px}
.intro-name{color:var(--teal);font-weight:700;margin:0 0 16px;font-size:14px;line-height:1.35}
.intro-card p{color:var(--txt);margin:0 0 14px}
.chips{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin:4px 0 16px}
.chips span{background:var(--dim);color:var(--teal);border:1px solid rgba(20,214,192,.3);border-radius:999px;padding:5px 12px;font-weight:700;font-size:12px;letter-spacing:.05em}
.intro-card ul{list-style:none;padding:0;margin:0 0 20px;text-align:left}
.intro-card li{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px 10px 38px;margin-bottom:8px;position:relative;color:var(--mut);font-size:14px}
.intro-card li:before{content:"\2713";position:absolute;left:12px;top:9px;color:var(--teal);font-weight:800}
.splash{position:fixed;inset:0;z-index:300;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:24px;text-align:center;cursor:pointer;
background:radial-gradient(800px 520px at 50% 30%,rgba(20,214,192,.16),transparent),radial-gradient(600px 400px at 100% 100%,rgba(20,214,192,.08),transparent),var(--bg)}
.splash.out{animation:sfade .5s ease both;pointer-events:none}@keyframes sfade{to{opacity:0;visibility:hidden}}
.s-logo{width:92px;height:92px;border-radius:26px;box-shadow:0 0 0 0 rgba(20,214,192,.5);animation:pop .6s cubic-bezier(.2,1.4,.4,1) both,pulse 2s 0.8s ease-out infinite}
.s-logo .draw{stroke-dasharray:1;stroke-dashoffset:1;animation:draw 1.1s .25s ease forwards}
@keyframes draw{to{stroke-dashoffset:0}}@keyframes pop{from{opacity:0;transform:scale(.5) rotate(-12deg)}to{opacity:1;transform:none}}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(20,214,192,.45)}100%{box-shadow:0 0 0 30px rgba(20,214,192,0)}}
.s-name{margin-top:22px;font-size:30px;font-weight:800;letter-spacing:.14em;text-transform:uppercase;opacity:0;animation:rise .6s .7s ease forwards;
background:linear-gradient(90deg,var(--teal),#9bfff1,var(--teal));background-size:200% 100%;-webkit-background-clip:text;background-clip:text;color:transparent;-webkit-text-fill-color:transparent;animation:rise .6s .7s ease forwards,shine 2.4s 1s linear infinite}
.s-sub{margin-top:6px;color:var(--mut);font-size:13.5px;max-width:320px;opacity:0;animation:rise .6s .95s ease forwards}
.s-credit{margin-top:26px;color:var(--mut);font-size:13px;letter-spacing:.08em;opacity:0;animation:rise .6s 1.3s ease forwards}.s-credit b{color:var(--txt);letter-spacing:.12em}
.s-bar{margin-top:22px;width:min(240px,70vw);height:5px;background:var(--card2);border-radius:99px;overflow:hidden;opacity:0;animation:rise .4s 1.2s ease forwards}
.s-bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--teal2),var(--teal));box-shadow:0 0 12px rgba(20,214,192,.7);animation:fill 1.9s 1.2s ease-in-out forwards}
@keyframes fill{to{width:100%}}
.s-status{margin-top:10px;color:var(--teal);font-size:12px;min-height:16px;opacity:0;animation:rise .4s 1.3s ease forwards}
.s-skip{position:absolute;bottom:calc(18px + env(safe-area-inset-bottom));color:var(--mut);font-size:11px;opacity:0;animation:rise .4s 1.6s ease forwards}
@keyframes rise{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:none}}@keyframes shine{to{background-position:-200% 0}}
.ovl{position:fixed;inset:0;z-index:90;background:rgba(0,0,0,.7);backdrop-filter:blur(4px);display:flex;align-items:center;justify-content:center;padding:16px;animation:fadeo .2s ease both}
@keyframes fadeo{from{opacity:0}to{opacity:1}}
.modal{width:100%;max-width:400px;background:linear-gradient(180deg,var(--card),var(--bg2));border:1px solid var(--line);border-radius:20px;padding:20px;animation:fade .25s ease both;box-shadow:0 20px 60px rgba(0,0,0,.6)}
"""


# --------------------------------------------------------------------------- #
# Front-end assets (JavaScript)
# --------------------------------------------------------------------------- #
APP_JS = r'''
(function(){
'use strict';
var $=function(s,r){return (r||document).querySelector(s)};
var $$=function(s,r){return Array.prototype.slice.call((r||document).querySelectorAll(s))};
var CSRF=($('meta[name=csrf]')||{}).content||'';
var MAXB=1024*1024*1024, CONC=4;
function pickChunk(n){return n>256*1024*1024?8*1024*1024:4*1024*1024}
var EXT=['apk','zip','rar','pdf','png','jpg','jpeg','txt'];
var PAGE=document.body.dataset.page;
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function fmtSize(n){var u=['B','KB','MB','GB'],i=0;n=Number(n)||0;while(n>=1024&&i<3){n/=1024;i++}return (i?n.toFixed(n>=100?0:1):n)+' '+u[i]}
function fmtDate(t){try{return new Date(t*1000).toLocaleString([], {dateStyle:'medium',timeStyle:'short'})}catch(e){return ''}}
function sleep(ms){return new Promise(function(r){setTimeout(r,ms)})}
function extOf(n){var i=n.lastIndexOf('.');return i<0?'':n.slice(i+1).toLowerCase()}

function toast(msg,type){
  var box=$('#toasts'); if(!box) return;
  var t=document.createElement('div'); t.className='toast '+(type||''); t.textContent=msg; box.appendChild(t);
  setTimeout(function(){t.classList.add('out');setTimeout(function(){t.remove()},300)},type==='err'?5000:3200);
}
function api(path,o){
  o=o||{}; var opt={method:o.method||'GET',credentials:'same-origin',headers:{'X-CSRF-Token':CSRF}};
  if(o.body!==undefined){opt.headers['Content-Type']='application/json';opt.body=JSON.stringify(o.body)}
  return fetch(path,opt).then(function(r){
    return r.json().catch(function(){return {}}).then(function(d){
      if(r.status===401&&PAGE==='dash'){location.reload();}
      if(!r.ok||d.ok===false){var e=new Error(d.error||('Request failed ('+r.status+')'));e.status=r.status;e.data=d;throw e}
      return d;
    });
  },function(){throw new Error('Network error. Check your connection.')});
}
function eyes(root){$$('.eye',root).forEach(function(b){b.onclick=function(){
  var i=b.parentNode.querySelector('input'); var show=i.type==='password'; i.type=show?'text':'password'; b.textContent=show?'Hide':'Show';}})}

/* ---------------------------------------------------------------- AUTH */
function initAuth(){
  eyes(document);
  $$('.tab').forEach(function(t){t.onclick=function(){
    $$('.tab').forEach(function(x){x.classList.toggle('on',x===t)});
    $('#f-login').classList.toggle('hidden',t.dataset.tab!=='login');
    $('#f-reg').classList.toggle('hidden',t.dataset.tab!=='reg');
  }});
  function submit(form,errEl,url,getBody,check){
    form.addEventListener('submit',function(ev){
      ev.preventDefault(); errEl.textContent='';
      var body=getBody(); var msg=check(body); if(msg){errEl.textContent=msg;return}
      var btn=$('button[type=submit]',form); btn.disabled=true; var old=btn.textContent; btn.textContent='Please wait...';
      api(url,{method:'POST',body:body}).then(function(){toast('Welcome','ok');location.href='/'}).catch(function(e){
        errEl.textContent=e.message; toast(e.message,'err'); btn.disabled=false; btn.textContent=old});
    });
  }
  submit($('#f-login'),$('#l-err'),'/api/login',function(){return {username:$('#l-user').value.trim(),password:$('#l-pass').value}},
    function(b){return (!b.username||!b.password)?'Enter your username and password.':''});
  submit($('#f-reg'),$('#r-err'),'/api/register',function(){return {username:$('#r-user').value.trim(),password:$('#r-pass').value,confirm:$('#r-pass2').value}},
    function(b){
      if(!/^[A-Za-z0-9_.-]{3,24}$/.test(b.username))return 'Username must be 3-24 characters: letters, numbers, dot, dash, underscore.';
      if(b.password.length<8)return 'Password must be at least 8 characters.';
      if(b.password!==b.confirm)return 'Passwords do not match.';return ''});
}

/* ----------------------------------------------------------- DASHBOARD */
var view, navId=0, FILES={}, TASKS=[];
function modal(html){
  var o=document.createElement('div'); o.className='ovl'; o.innerHTML='<div class="modal">'+html+'</div>';
  $('#modals').appendChild(o);
  function close(){o.remove()}
  o.addEventListener('mousedown',function(e){if(e.target===o)close()});
  $$('[data-x]',o).forEach(function(b){b.onclick=close});
  eyes(o);
  return {el:o,close:close};
}
function confirmBox(title,msg,okLabel){
  return new Promise(function(res){
    var m=modal('<h3>'+esc(title)+'</h3><p class="mut">'+esc(msg)+'</p><div class="row"><button class="btn ghost" data-x type="button">Cancel</button><button class="btn danger" id="cok" type="button">'+esc(okLabel||'Confirm')+'</button></div>');
    $('#cok',m.el).onclick=function(){m.close();res(true)};
    m.el.addEventListener('click',function(e){if(e.target.hasAttribute&&e.target.hasAttribute('data-x'))res(false)});
    m.el.addEventListener('mousedown',function(e){if(e.target===m.el)res(false)});
  });
}
function startDownload(url){var a=document.createElement('a');a.href=url;a.download='';document.body.appendChild(a);a.click();a.remove()}
function askDownload(f){
  var m=modal('<h3>Private file</h3><p class="mut">Enter the password for <b>'+esc(f.name)+'</b></p><div class="field"><div class="pw"><input class="inp" id="mpw" type="password" placeholder="File password" autocomplete="off"><button type="button" class="eye">Show</button></div></div><div class="err" id="merr"></div><div class="row"><button class="btn ghost" data-x type="button">Cancel</button><button class="btn" id="mok" type="button">Download</button></div>');
  var inp=$('#mpw',m.el),err=$('#merr',m.el),ok=$('#mok',m.el); inp.focus();
  function go(){
    if(!inp.value){err.textContent='Enter the password.';return}
    ok.disabled=true; err.textContent='';
    api('/api/files/'+f.id+'/token',{method:'POST',body:{password:inp.value}}).then(function(d){
      m.close(); startDownload(d.url); toast('Download started','ok');
    }).catch(function(e){err.textContent=e.message;ok.disabled=false;inp.select()});
  }
  ok.onclick=go; inp.addEventListener('keydown',function(e){if(e.key==='Enter')go()});
}
function fileRow(f){
  FILES[f.id]=f;
  return '<div class="frow" data-id="'+esc(f.id)+'"><div class="ficon">'+esc((extOf(f.name)||'file').toUpperCase().slice(0,4))+'</div>'+
  '<div class="finfo"><div class="fname">'+esc(f.name)+'</div><div class="fmeta"><span class="badge '+f.visibility+'">'+(f.visibility==='private'?'Private':'Public')+'</span>'+
  fmtSize(f.size)+' &middot; '+esc(fmtDate(f.created))+(f.mine?' &middot; '+f.downloads+' download'+(f.downloads===1?'':'s'):'')+
  (f.owner&&!f.mine?' &middot; by <a href="#u/'+encodeURIComponent(f.owner)+'">'+esc(f.owner)+'</a>':'')+'</div></div>'+
  '<div class="facts"><button class="btn sm" data-act="dl" type="button">Download</button>'+(f.mine?'<button class="btn sm danger" data-act="del" type="button">Delete</button>':'')+'</div></div>';
}
function userRow(u){
  return '<div class="urow" data-user="'+esc(u.username)+'"><div class="av">'+esc(u.username[0].toUpperCase())+'</div><div class="uinfo"><button class="uname" data-act="open" type="button">'+esc(u.username)+'</button>'+
  '<div class="usub">'+u.public+' public &middot; '+u.private+' private</div></div>'+
  '<button class="btn sm ghost" data-act="open" type="button">Profile</button>'+
  '<button class="btn sm '+(u.friend?'ghost':'')+'" data-act="friend" data-f="'+(u.friend?1:0)+'" type="button">'+(u.friend?'Remove':'Add Friend')+'</button></div>';
}
function setNav(v){$$('.nav button').forEach(function(b){b.classList.toggle('on',b.dataset.v===v)})}

/* ---- upload views ---- */
function makeTask(file,vis){
  var t={file:file,vis:vis,cancelled:false,done:false,xhrs:[],id:null,t0:Date.now()};
  t.el=document.createElement('div'); t.el.className='task';
  t.el.innerHTML='<div class="t-top"><div class="t-name">'+esc(file.name)+'</div><span class="badge '+vis+'">'+vis+'</span></div>'+
   '<div class="t-meta"><span>'+fmtSize(file.size)+'</span><span class="t-state">Waiting</span><span class="t-pct">0%</span></div><div class="bar"><i></i></div><div class="t-act"></div>';
  t.state=function(s,c){var e=$('.t-state',t.el);e.textContent=s;e.className='t-state'+(c?' '+c:'')};
  t.progress=function(f){f=Math.max(0,Math.min(1,f));$('.bar i',t.el).style.width=(f*100).toFixed(1)+'%';
    var sec=(Date.now()-t.t0)/1000,sp=sec>0.5?(f*file.size/sec):0;
    $('.t-pct',t.el).textContent=Math.floor(f*100)+'%'+(sp&&f<1?' · '+fmtSize(sp)+'/s':'')};
  t.actions=function(){var a=$('.t-act',t.el);
    if(t.done){a.innerHTML='<button class="btn sm ghost" type="button">Dismiss</button>';a.firstChild.onclick=function(){t.el.remove();TASKS=TASKS.filter(function(x){return x!==t})}}
    else{a.innerHTML='<button class="btn sm danger" type="button">Cancel</button>';a.firstChild.onclick=function(){t.cancelled=true;t.xhrs.slice().forEach(function(x){try{x.abort()}catch(e){}})}}};
  t.actions(); TASKS.push(t); return t;
}
function cancelErr(){var e=new Error('Cancelled');e.cancelled=true;e.fatal=true;return e}
function xhrChunk(task,id,idx,blob,onp){
  return new Promise(function(res,rej){
    var x=new XMLHttpRequest(); task.xhrs.push(x);
    function drop(){var k=task.xhrs.indexOf(x);if(k>=0)task.xhrs.splice(k,1)}
    x.open('POST','/api/upload/'+id+'/chunk?i='+idx);
    x.setRequestHeader('X-CSRF-Token',CSRF); x.setRequestHeader('Content-Type','application/octet-stream');
    x.timeout=300000;
    x.upload.onprogress=function(e){if(e.lengthComputable)onp(e.loaded)};
    x.onload=function(){drop();var d={};try{d=JSON.parse(x.responseText)}catch(e){}
      if(x.status>=200&&x.status<300&&d.ok)return res(d);
      var er=new Error(d.error||('Server error '+x.status));er.status=x.status;
      er.fatal=(x.status>=400&&x.status<500&&[408,429].indexOf(x.status)<0);rej(er)};
    x.onerror=function(){drop();rej(new Error('Network error'))};
    x.ontimeout=function(){drop();rej(new Error('Timed out'))};
    x.onabort=function(){drop();rej(cancelErr())};
    x.send(blob);
  });
}
function runUpload(task,pw){
  var file=task.file, cs=pickChunk(file.size);
  task.state('Starting...');
  return api('/api/upload/init',{method:'POST',body:{name:file.name,size:file.size,visibility:task.vis,password:pw,chunk_size:cs}}).then(function(init){
    task.id=init.id; cs=init.chunk_size; var total=init.total;
    task.state('Uploading'); task.t0=Date.now();
    var next=0, doneBytes=0, inflight={}, failed=null;
    function sizeOf(i){return Math.min(cs,file.size-i*cs)}
    function report(){var b=doneBytes;for(var k in inflight)b+=inflight[k];task.progress(b/file.size)}
    function abortAll(){task.xhrs.slice().forEach(function(x){try{x.abort()}catch(e){}})}
    function sendChunk(i,tries){
      var blob=file.slice(i*cs,i*cs+sizeOf(i));
      return xhrChunk(task,task.id,i,blob,function(l){inflight[i]=l;report()}).then(function(){
        delete inflight[i]; doneBytes+=sizeOf(i); report();
      },function(e){
        delete inflight[i]; report();
        if(e.fatal||failed||task.cancelled)throw e;
        tries++; if(tries>8)throw e;
        task.state('Retrying part '+(i+1)+' ('+tries+')...');
        return sleep(Math.min(700*tries,6000)).then(function(){
          if(failed||task.cancelled)throw e;
          task.state('Uploading'); return sendChunk(i,tries);
        });
      });
    }
    function worker(){
      return new Promise(function(resolve){
        (function step(){
          if(failed)return resolve();
          if(task.cancelled){failed=failed||cancelErr();return resolve()}
          if(next>=total)return resolve();
          var i=next++;
          sendChunk(i,0).then(step,function(e){failed=failed||e;abortAll();resolve()});
        })();
      });
    }
    var ws=[]; for(var w=0;w<Math.min(CONC,total);w++)ws.push(worker());
    return Promise.all(ws).then(function(){
      if(failed)throw failed; if(task.cancelled)throw cancelErr();
    });
  }).then(function(){
    task.state('Finalizing...'); return api('/api/upload/'+task.id+'/finish',{method:'POST'});
  }).then(function(d){
    task.done=true; task.progress(1); task.state('Completed','ok'); task.actions(); toast('Uploaded '+file.name,'ok'); return d.file;
  }).catch(function(e){
    task.done=true; $('.bar',task.el).classList.add('bad');
    if(e.cancelled||task.cancelled){task.state('Cancelled','bad'); if(task.id)api('/api/upload/'+task.id,{method:'DELETE'}).catch(function(){})}
    else{task.state('Failed: '+e.message,'bad'); toast(e.message,'err')}
    task.actions(); throw e;
  });
}
function uploadView(vis){
  var priv=vis==='private';
  view.innerHTML='<h1>'+(priv?'Private Upload':'Public Upload')+'</h1><p class="sub">'+(priv?'Every private file gets its own password. Others must enter it to download.':'Public files can be viewed and downloaded by any logged-in user.')+'</p>'+
  '<div class="card"><label class="drop" id="drop" for="pick"><div class="drop-ic">&#8679;</div><b>Tap to choose a file</b><span class="mut">or drop it here</span><small>APK, ZIP, RAR, PDF, PNG, JPG, TXT &middot; max 1 GB</small></label>'+
  '<input type="file" id="pick" hidden accept=".apk,.zip,.rar,.pdf,.png,.jpg,.jpeg,.txt"><div id="sel" class="sel hidden"></div>'+
  (priv?'<div class="field"><label for="fpw">File password</label><div class="pw"><input class="inp" id="fpw" type="password" autocomplete="new-password" placeholder="At least 4 characters"><button type="button" class="eye">Show</button></div><small>Share this password only with people you trust.</small></div>':'')+
  '<div class="err" id="uerr"></div><button class="btn block" id="go" type="button" disabled>Upload '+(priv?'Private':'Public')+' File</button></div>'+
  '<h2>Uploads</h2><div id="tasks" class="list"></div>'+(priv?'':'<h2>Public library</h2><div id="lib" class="list"><div class="skel"></div></div>');
  eyes(view);
  var pick=$('#pick'),sel=$('#sel'),go=$('#go'),err=$('#uerr'),drop=$('#drop'),chosen=null;
  TASKS.forEach(function(t){$('#tasks').appendChild(t.el)});
  if(!TASKS.length)$('#tasks').innerHTML='<div class="empty" id="notask">No uploads yet.</div>';
  function choose(f){
    err.textContent='';
    if(!f){chosen=null;sel.classList.add('hidden');go.disabled=true;return}
    if(EXT.indexOf(extOf(f.name))<0){err.textContent='File type not supported. Allowed: APK, ZIP, RAR, PDF, PNG, JPG, TXT.';return}
    if(f.size<=0){err.textContent='That file is empty.';return}
    if(f.size>MAXB){err.textContent='File is larger than 1 GB.';return}
    chosen=f; sel.classList.remove('hidden');
    sel.innerHTML='<div><b>'+esc(f.name)+'</b><div class="mut">'+fmtSize(f.size)+' &middot; Ready</div></div><button type="button">Remove</button>';
    sel.querySelector('button').onclick=function(){pick.value='';choose(null)}; go.disabled=false;
  }
  pick.onchange=function(){choose(pick.files[0])};
  ['dragenter','dragover'].forEach(function(n){drop.addEventListener(n,function(e){e.preventDefault();drop.classList.add('over')})});
  ['dragleave','drop'].forEach(function(n){drop.addEventListener(n,function(e){e.preventDefault();drop.classList.remove('over')})});
  drop.addEventListener('drop',function(e){if(e.dataTransfer&&e.dataTransfer.files.length)choose(e.dataTransfer.files[0])});
  go.onclick=function(){
    if(!chosen)return; var pw='';
    if(priv){pw=$('#fpw').value;if(pw.length<4){err.textContent='File password must be at least 4 characters.';return}}
    var nt=$('#notask'); if(nt)nt.remove();
    var task=makeTask(chosen,vis); $('#tasks').insertBefore(task.el,$('#tasks').firstChild);
    runUpload(task,pw).then(function(){if(!priv&&$('#lib'))loadLib(0,true)},function(){});
    pick.value=''; choose(null); if(priv)$('#fpw').value='';
  };
  if(!priv)loadLib(0,true);
}
function loadLib(offset,reset){
  var box=$('#lib'); if(!box)return;
  api('/api/public?offset='+offset).then(function(d){
    if(!$('#lib'))return;
    var old=$('#more',box); if(old)old.remove();
    if(reset)box.innerHTML='';
    if(!d.files.length&&reset){box.innerHTML='<div class="empty">No public files yet. Be the first to upload one.</div>';return}
    box.insertAdjacentHTML('beforeend',d.files.map(fileRow).join(''));
    if(d.more){box.insertAdjacentHTML('beforeend','<button class="btn ghost" id="more" type="button">Load more</button>');$('#more',box).onclick=function(){loadLib(d.next,false)}}
  }).catch(function(e){box.innerHTML='<div class="empty">'+esc(e.message)+'</div>'});
}

/* ---- my files ---- */
function filesView(my){
  view.innerHTML='<h1>My Files</h1><p class="sub">Everything you have uploaded.</p><div id="mf" class="list"><div class="skel"></div><div class="skel"></div></div>';
  return api('/api/files/mine').then(function(d){
    if(my!==navId)return;
    var tot=d.files.reduce(function(a,f){return a+f.size},0);
    $('#mf').outerHTML='<div class="stats"><div class="stat"><b>'+d.files.length+'</b><span>Files</span></div><div class="stat"><b>'+d.files.filter(function(f){return f.visibility==='private'}).length+'</b><span>Private</span></div><div class="stat"><b>'+fmtSize(tot)+'</b><span>Storage</span></div></div>'+
      '<div id="mf" class="list">'+(d.files.length?d.files.map(fileRow).join(''):'<div class="empty">You have not uploaded any files yet.</div>')+'</div>';
  });
}

/* ---- friends ---- */
function friendsView(my){
  view.innerHTML='<h1>Friends</h1><p class="sub">Search users by username and open their profiles.</p>'+
  '<div class="card"><input class="inp" id="q" placeholder="Search username..." autocomplete="off" autocapitalize="off" spellcheck="false"><div id="res" class="list" style="margin-top:10px"></div></div>'+
  '<h2>My friends</h2><div id="fl" class="list"><div class="skel"></div></div>'+
  '<h2>All accounts</h2><div id="al" class="list"><div class="skel"></div></div>';
  var timer=null,last='';
  $('#q').addEventListener('input',function(){
    var q=this.value.trim(); clearTimeout(timer);
    if(!q){$('#res').innerHTML='';return}
    timer=setTimeout(function(){
      last=q; api('/api/users/search?q='+encodeURIComponent(q)).then(function(d){
        if(q!==last||!$('#res'))return;
        $('#res').innerHTML=d.users.length?d.users.map(userRow).join(''):'<div class="empty">No users found.</div>';
      }).catch(function(e){toast(e.message,'err')});
    },300);
  });
  loadAll(my);
  return loadFriends(my);
}
function loadAll(my){
  return api('/api/userlist').then(function(d){
    if(my!==undefined&&my!==navId)return; var b=$('#al'); if(!b)return;
    b.innerHTML=d.users.length?d.users.map(userRow).join(''):'<div class="empty">No other accounts yet.</div>';
  }).catch(function(e){var b=$('#al');if(b)b.innerHTML='<div class="empty">'+esc(e.message)+'</div>'});
}
function loadFriends(my){
  return api('/api/friends').then(function(d){
    if(my!==undefined&&my!==navId)return; var b=$('#fl'); if(!b)return;
    b.innerHTML=d.users.length?d.users.map(userRow).join(''):'<div class="empty">No friends yet. Search for a username above and add them.</div>';
  });
}

/* ---- profile ---- */
function profileView(name,my){
  view.innerHTML='<div class="skel"></div>';
  return api('/api/users/'+encodeURIComponent(name)).then(function(d){
    if(my!==navId)return;
    function sec(title,arr,msg){return '<h2>'+title+' ('+arr.length+')</h2><div class="list">'+(arr.length?arr.map(fileRow).join(''):'<div class="empty">'+msg+'</div>')+'</div>'}
    view.innerHTML='<div class="phead"><div class="av">'+esc(d.username[0].toUpperCase())+'</div><div style="flex:1"><h1>'+esc(d.username)+(d.me?' <span class="badge public">You</span>':'')+'</h1><div class="mut">Joined '+esc(fmtDate(d.created))+'</div></div>'+
      (d.me?'':'<button class="btn sm '+(d.friend?'ghost':'')+'" id="pf" data-f="'+(d.friend?1:0)+'" type="button">'+(d.friend?'Remove Friend':'Add Friend')+'</button>')+'</div>'+
      '<button class="btn ghost sm" id="back" type="button">&larr; Back</button>'+
      sec('Private Upload',d.private,'No private files. Private files need the owner\'s password to download.')+sec('Public Upload',d.public,'No public files.');
    $('#back').onclick=function(){history.length>1?history.back():(location.hash='#friends')};
    var pf=$('#pf'); if(pf)pf.onclick=function(){toggleFriend(d.username,pf)};
  });
}
function toggleFriend(name,btn){
  var is=btn.dataset.f==='1'; btn.disabled=true;
  api('/api/friends/'+encodeURIComponent(name),{method:is?'DELETE':'POST'}).then(function(){
    btn.dataset.f=is?'0':'1';
    var prof=btn.id==='pf';
    btn.textContent=is?(prof?'Add Friend':'Add Friend'):(prof?'Remove Friend':'Remove');
    btn.classList.toggle('ghost',!is);
    toast(is?'Removed '+name+' from friends':'Added '+name+' as a friend','ok');
    if($('#fl'))loadFriends();
    if($('#al'))loadAll();
  }).catch(function(e){toast(e.message,'err')}).then(function(){btn.disabled=false});
}

/* ---- settings ---- */
function settingsView(){
  view.innerHTML='<h1>Account Settings</h1><p class="sub">Manage your account.</p><div class="stats" id="st"><div class="stat"><b>-</b><span>Files</span></div><div class="stat"><b>-</b><span>Storage</span></div><div class="stat"><b>-</b><span>Joined</span></div></div>'+
  '<div class="card"><h3>Username</h3><div class="mut">'+esc(document.body.dataset.user)+'</div></div>'+
  '<div class="card"><h3>Change password</h3><form id="cp" novalidate>'+
  '<div class="field"><label>Current password</label><div class="pw"><input class="inp" id="cp0" type="password" autocomplete="current-password"><button type="button" class="eye">Show</button></div></div>'+
  '<div class="field"><label>New password</label><div class="pw"><input class="inp" id="cp1" type="password" autocomplete="new-password"><button type="button" class="eye">Show</button></div></div>'+
  '<div class="field"><label>Confirm new password</label><div class="pw"><input class="inp" id="cp2" type="password" autocomplete="new-password"><button type="button" class="eye">Show</button></div></div>'+
  '<div class="err" id="cperr"></div><button class="btn" type="submit">Update password</button></form></div>'+
  '<div class="card"><h3>Session</h3><p class="mut">Log out of this device.</p><button class="btn ghost" id="lo2" type="button">Logout</button></div>'+
  '<div class="card danger-zone"><h3>Danger zone</h3><p class="mut">Permanently delete your account and every file you uploaded.</p><button class="btn danger" id="delacc" type="button">Delete account</button></div>';
  eyes(view);
  api('/api/me').then(function(d){var s=$$('#st .stat b');if(s.length){s[0].textContent=d.files;s[1].textContent=fmtSize(d.bytes);s[2].textContent=new Date(d.created*1000).toLocaleDateString()}});
  $('#cp').onsubmit=function(e){
    e.preventDefault(); var er=$('#cperr'); er.textContent='';
    var a=$('#cp0').value,b=$('#cp1').value,c=$('#cp2').value;
    if(!a||!b){er.textContent='Fill in all fields.';return} if(b.length<8){er.textContent='New password must be at least 8 characters.';return}
    if(b!==c){er.textContent='New passwords do not match.';return}
    api('/api/account/password',{method:'POST',body:{current:a,new:b,confirm:c}}).then(function(){
      toast('Password updated','ok'); $('#cp').reset(); setTimeout(function(){location.reload()},700);
    }).catch(function(x){er.textContent=x.message;toast(x.message,'err')});
  };
  $('#lo2').onclick=logout;
  $('#delacc').onclick=function(){
    var m=modal('<h3>Delete account</h3><p class="mut">This cannot be undone. Enter your password to confirm.</p><div class="field"><div class="pw"><input class="inp" id="dpw" type="password" autocomplete="current-password"><button type="button" class="eye">Show</button></div></div><div class="err" id="derr"></div><div class="row"><button class="btn ghost" data-x type="button">Cancel</button><button class="btn danger" id="dok" type="button">Delete forever</button></div>');
    $('#dok',m.el).onclick=function(){
      api('/api/account/delete',{method:'POST',body:{password:$('#dpw',m.el).value}}).then(function(){location.href='/'}).catch(function(e){$('#derr',m.el).textContent=e.message});
    };
  };
}
function logout(){api('/api/logout',{method:'POST'}).then(function(){location.href='/'}).catch(function(){location.href='/'})}

/* ---- router ---- */
function route(){
  var h='private'; try{h=decodeURIComponent((location.hash||'#private').slice(1))}catch(e){}
  var my=++navId; setNav(h.indexOf('u/')===0?'friends':h);
  view.className='view'; void view.offsetWidth; view.className='view fade';
  var p;
  try{
    if(h==='private'||h==='public'){uploadView(h)}
    else if(h==='friends')p=friendsView(my);
    else if(h==='files')p=filesView(my);
    else if(h==='settings')settingsView();
    else if(h.indexOf('u/')===0)p=profileView(h.slice(2),my);
    else{location.hash='#private';return}
  }catch(e){view.innerHTML='<div class="empty">'+esc(e.message)+'</div>';return}
  if(p&&p.catch)p.catch(function(e){if(my===navId)view.innerHTML='<div class="empty">'+esc(e.message)+'</div>'});
}
function initDash(){
  view=$('#view');
  $$('.nav button').forEach(function(b){b.onclick=function(){location.hash='#'+b.dataset.v}});
  $('#logout').onclick=logout; $('#me-chip').onclick=function(){location.hash='#settings'};
  view.addEventListener('click',function(ev){
    var b=ev.target.closest('[data-act]'); if(!b)return;
    var act=b.dataset.act, row=b.closest('[data-id]'), urow=b.closest('[data-user]');
    if(act==='dl'&&row){var f=FILES[row.dataset.id]; if(!f)return;
      if(f.visibility==='public'||f.mine){startDownload('/download/'+f.id);toast('Download started','ok')}else askDownload(f)}
    else if(act==='del'&&row){var f2=FILES[row.dataset.id];
      confirmBox('Delete file','Delete "'+f2.name+'" permanently?','Delete').then(function(yes){
        if(!yes)return; api('/api/files/'+f2.id,{method:'DELETE'}).then(function(){
          row.style.transition='.25s';row.style.opacity='0';setTimeout(function(){row.remove()},250);delete FILES[f2.id];toast('File deleted','ok');
          if(location.hash==='#files')setTimeout(function(){route()},300);
        }).catch(function(e){toast(e.message,'err')})});}
    else if(act==='open'&&urow){location.hash='#u/'+encodeURIComponent(urow.dataset.user)}
    else if(act==='friend'&&urow){toggleFriend(urow.dataset.user,b)}
  });
  window.addEventListener('hashchange',route); route();
}
function introSeen(){try{return localStorage.getItem('vpt_intro_v1')==='1'}catch(e){return false}}
function introMark(){try{localStorage.setItem('vpt_intro_v1','1')}catch(e){}}
function showIntro(){
  if(introSeen())return;
  var o=document.createElement('div'); o.className='intro';
  o.innerHTML='<div class="intro-card"><svg class="logo" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#061112"/><path d="M8 24V8l16 16V8" fill="none" stroke="#14d6c0" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/></svg>'+
  '<h1>Welcome</h1><div class="intro-name">Virtual Phone Important Documents &amp; APK Transfer to Real Phone</div>'+
  '<p>The name says APK, but this is <b>not only for APKs</b>. It brings your <b>important files and documents</b> from the Virtual Phone to your Real Phone.</p>'+
  '<div class="chips"><span>APK</span><span>ZIP</span><span>RAR</span><span>PDF</span><span>PNG</span><span>JPG</span><span>TXT</span></div>'+
  '<ul><li>Documents, text files, archives, photos and APKs, up to 1 GB each.</li>'+
  '<li>Have a folder? Compress it into a ZIP first, then upload the ZIP.</li>'+
  '<li>Private files get their own password. Public files can be downloaded by any logged-in user.</li>'+
  '<li>No Google Drive, no Telegram, no phone number needed.</li></ul>'+
  '<button class="btn block" id="intro-go" type="button">Get Started</button></div>';
  document.body.appendChild(o);
  $('#intro-go',o).onclick=function(){introMark();o.classList.add('out');setTimeout(function(){o.remove()},300)};
}
function runSplash(){
  var s=$('#splash'); if(!s)return;
  var seen=false; try{seen=sessionStorage.getItem('vpt_splash')==='1'}catch(e){}
  if(seen){s.remove();return}
  try{sessionStorage.setItem('vpt_splash','1')}catch(e){}
  var st=$('.s-status',s), timers=[];
  function end(){timers.forEach(clearTimeout);timers=[];if(!s.parentNode||s.classList.contains('out'))return;
    s.classList.add('out');setTimeout(function(){if(s.parentNode)s.remove()},520)}
  timers.push(setTimeout(function(){st.textContent='Preparing storage...'},1500));
  timers.push(setTimeout(function(){st.textContent='Ready'},2500));
  timers.push(setTimeout(end,3200));
  s.addEventListener('click',end);
}
runSplash();
if(PAGE==='auth')initAuth();else initDash();
showIntro();
})();
'''


# --------------------------------------------------------------------------- #
# Start  (terminal UI: port prompt, Cloudflare tunnel, green theme)
# --------------------------------------------------------------------------- #
init_db()
cleanup_stale_uploads(force=True)

CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
TUNNEL_RE = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")


def _c(code, text):
    return "\033[%sm%s\033[0m" % (code, text) if USE_COLOR else text


def green(t):   return _c("32", t)
def bgreen(t):  return _c("1;92", t)
def dgreen(t):  return _c("2;32", t)
def white(t):   return _c("1;97", t)
def yellow(t):  return _c("1;93", t)
def red(t):     return _c("1;91", t)
def tag(t):     return _c("1;30;102", t)       # black text on bright-green background


def box(rows):
    """rows: list of (text, style_function). Draws a green box sized to the longest row."""
    width = max(len(t) for t, _ in rows) + 4
    out = [bgreen("  \u2554" + "\u2550" * width + "\u2557")]
    for text, style in rows:
        pad = width - 2 - len(text)
        left = (pad // 2) if style is tag else 0
        body = " " * (1 + left) + text + " " * (pad - left + 1)
        inner = style(body) if style is tag else (" " + style(text) + " " * (width - 1 - len(text)))
        out.append(bgreen("  \u2551") + inner + bgreen("\u2551"))
    out.append(bgreen("  \u255a" + "\u2550" * width + "\u255d"))
    return "\n".join(out)


def load_config():
    try:
        with open(CONFIG_PATH, "r") as fh:
            d = json.load(fh)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w") as fh:
            json.dump(cfg, fh)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def port_problem(port, host):
    """None if the port can be used, otherwise a short reason."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
    except PermissionError:
        return "Port %d needs root on Android. Use 1024 or higher, for example 8080." % port
    except OSError as e:
        if e.errno in (98, 48, 10048):
            return "Port %d is already in use. Choose another one." % port
        return "Port %d cannot be used: %s" % (port, e)
    finally:
        s.close()
    return None


def ask_port(host, default=5000):
    print()
    print(bgreen("  FIRST-TIME SETUP") + dgreen("  -  choose the port for the server"))
    print(dgreen("  Any free port works, for example 8080, 5000 or 8888. It is remembered for next time."))
    while True:
        try:
            raw = input(green("  Enter port ") + dgreen("[%d]" % default) + green(": ")).strip() or str(default)
        except EOFError:
            raw = str(default)
        if not raw.isdigit() or not (1 <= int(raw) <= 65535):
            print(red("  x ") + "That is not a valid port number (1-65535).")
            continue
        port = int(raw)
        problem = port_problem(port, host)
        if problem:
            print(red("  x ") + problem)
            continue
        return port


def choose_port(host, cfg):
    """Custom port (Y) or default port 5000 (N). The choice is remembered, but asked again on request."""
    print()
    if ask_yes_no("Use a CUSTOM port?  (Y = custom port, N = default port 5000)", False):
        port = ask_port(host, cfg.get("port", 8080))
    else:
        port = 5000
        problem = port_problem(port, host)
        if problem:
            print(yellow("  ! ") + problem)
            port = ask_port(host, 8080)
    cfg["port"] = port
    save_config(cfg)
    return port


def resolve_port(host, argv):
    interactive = sys.stdin.isatty()
    cfg = load_config()
    if "--port" in argv:
        try:
            port = int(argv[argv.index("--port") + 1])
        except (IndexError, ValueError):
            print(red("  x ") + "Use it like:  --port 8080")
            sys.exit(2)
        problem = port_problem(port, host)
        if problem:
            print(red("  x ") + problem)
            sys.exit(2)
        cfg["port"] = port
        save_config(cfg)
        return port
    if os.environ.get("PORT", "").isdigit():
        return int(os.environ["PORT"])
    if "--setup" in argv or "port" not in cfg:
        if not interactive:
            return 5000
        return choose_port(host, cfg)
    port = int(cfg["port"])
    if interactive and not ask_yes_no("Saved port is %d. Use it again?  (N = choose a new port)" % port, True):
        return choose_port(host, cfg)
    problem = port_problem(port, host)
    if problem:
        print(yellow("  ! ") + problem)
        if not interactive:
            sys.exit(2)
        return choose_port(host, cfg)
    return port


_stop = threading.Event()
_tunnel_proc = [None]


def copy_to_clipboard(text):
    exe = shutil.which("termux-clipboard-set")
    if not exe:
        return False
    try:
        subprocess.run([exe], input=text.encode(), timeout=4, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def show_tunnel_banner(url, port):
    try:
        with open(os.path.join(DATA_DIR, "last_link.txt"), "w") as fh:
            fh.write(url + "\n")
    except OSError:
        pass
    print()
    print(url, flush=True)
    copy_to_clipboard(url)
    print()


def link_works(url):
    """True when the public link already answers with OUR website (not a Cloudflare error page)."""
    try:
        ctx = ssl._create_unverified_context()      # only a reachability check, nothing private is sent
        req = urllib.request.Request(url + "/assets/app.css", headers={"X-Nexora-Probe": "1", "User-Agent": "nexora-probe"})
        with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
            return r.status == 200 and "text/css" in (r.headers.get("Content-Type") or "")
    except Exception:
        return False


def _spinner(label, stop_evt):
    frames = "\u280b\u2819\u2839\u2838\u283c\u2834\u2826\u2827\u2807\u280f"
    t0 = time.time()
    i = 0
    _spin["on"] = True
    try:
        while not stop_evt.is_set():
            sys.stdout.write("\r\033[2K  %s %s %ds" % (green(frames[i % len(frames)]), label, int(time.time() - t0)))
            sys.stdout.flush()
            i += 1
            stop_evt.wait(0.1)
    finally:
        _spin["on"] = False
        sys.stdout.write("\r\033[2K")
        sys.stdout.flush()


def announce_when_ready(url, port, registered):
    done = threading.Event()
    if sys.stdout.isatty():
        threading.Thread(target=_spinner, args=("Getting your public link ready, please wait...", done),
                         daemon=True).start()
    else:
        print(dgreen("  Please wait, getting the link ready (about 10-40 seconds)..."), flush=True)
    try:
        _wait_for_link(url, registered)
    finally:
        done.set()
        time.sleep(0.25)
    if _stop.is_set():
        return
    show_tunnel_banner(url, port)


def _wait_for_link(url, registered):
    registered.wait(45)                    # cloudflared says its tunnel connection is up
    _stop.wait(3)
    good = 0
    deadline = time.time() + 120
    while time.time() < deadline and not _stop.is_set():
        good = good + 1 if link_works(url) else 0
        if good >= 2:                      # must answer twice in a row
            break
        _stop.wait(3)


def tunnel_worker(port):
    exe = shutil.which("cloudflared")
    if not exe:
        print(yellow("  ! cloudflared is not installed, so no public link was made."))
        print(green("    Install it with:  ") + white("pkg install cloudflared -y") + green("  then start this app again."))
        print(dgreen("    The server still works on this phone: http://127.0.0.1:%d" % port))
        return
    # wait until the web server accepts connections
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.2)
    attempt = 0
    while not _stop.is_set():
        attempt += 1
        last = collections.deque(maxlen=6)
        found = False
        registered = threading.Event()
        try:
            proc = subprocess.Popen(
                [exe, "tunnel", "--url", "http://127.0.0.1:%d" % port, "--no-autoupdate", "--protocol", "http2"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, bufsize=1)
        except OSError as e:
            print(red("  x ") + "Could not start cloudflared: %s" % e)
            return
        _tunnel_proc[0] = proc
        started = time.time()
        for line in proc.stdout:
            line = ANSI_RE.sub("", line).rstrip()
            last.append(line)
            if "Registered tunnel connection" in line:
                registered.set()
            m = TUNNEL_RE.search(line)
            if m and not found:
                found = True
                threading.Thread(target=announce_when_ready, args=(m.group(0), port, registered),
                                 daemon=True).start()
        proc.wait()
        if _stop.is_set():
            return
        if not found:
            print(red("  x ") + "The tunnel did not start. Last messages from cloudflared:")
            for ln in last:
                print(dgreen("      " + ln[:110]))
            print(yellow("  ! ") + "Check that the phone has internet. Retrying in 8 seconds...")
        else:
            print(yellow("  ! ") + "The tunnel stopped. Making a NEW link in 5 seconds...")
        _stop.wait(5 if found and time.time() - started > 30 else 8)


def print_header():
    print()
    print(bgreen("  Virtual Phone >> Real Phone") + dgreen("   |   Developed by %s" % CREDIT_NAME))
    print()


def ask_yes_no(question, default=True):
    hint = "Y/n" if default else "y/N"
    while True:
        try:
            raw = input(green("  " + question + " ") + dgreen("[%s]" % hint) + green(": ")).strip().lower()
        except EOFError:
            return default
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print(red("  x ") + "Type Y or N.")


def _fmt_bytes(n):
    u = ["B", "KB", "MB", "GB"]
    i = 0
    n = float(n or 0)
    while n >= 1024 and i < 3:
        n /= 1024
        i += 1
    return ("%d %s" % (n, u[i])) if i == 0 else ("%.1f %s" % (n, u[i]))


def _admin_db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def admin_delete_user(uid):
    c = _admin_db()
    try:
        for r in c.execute("SELECT stored FROM files WHERE owner_id=?", (uid,)).fetchall():
            remove_stored(r["stored"])
        for r in c.execute("SELECT id FROM uploads WHERE owner_id=?", (uid,)).fetchall():
            _rm(os.path.join(TMP_DIR, r["id"] + ".part"))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
        c.commit()
    finally:
        c.close()


def _ask_secret(label):
    try:
        return getpass.getpass("  " + label)
    except (EOFError, KeyboardInterrupt):
        raise
    except Exception:
        return input("  " + label)


def admin_login():
    cfg = load_config()
    adm = cfg.get("admin")
    print()
    if not isinstance(adm, dict) or not adm.get("user") or not adm.get("pw_hash"):
        print(bgreen("  ADMIN CONSOLE") + dgreen("  -  first time: create the admin login"))
        while True:
            user = input("  New admin username: ").strip()
            if len(user) < 3:
                print(red("  x ") + "At least 3 characters.")
                continue
            pw = _ask_secret("New admin password: ")
            if len(pw) < 6:
                print(red("  x ") + "Password must be at least 6 characters.")
                continue
            if pw != _ask_secret("Repeat password:    "):
                print(red("  x ") + "Passwords do not match.")
                continue
            break
        cfg["admin"] = {"user": user, "pw_hash": generate_password_hash(pw, method=PBKDF2)}
        save_config(cfg)
        print(green("  \u2713 ") + "Admin created.")
        return True
    print(bgreen("  ADMIN CONSOLE") + dgreen("  -  login"))
    for _ in range(5):
        user = input("  Admin username: ").strip()
        pw = _ask_secret("Admin password: ")
        user_ok = hmac.compare_digest(user.encode(), str(adm["user"]).encode())
        pw_ok = check_password_hash(adm["pw_hash"], pw)
        if user_ok and pw_ok:
            return True
        print(red("  x ") + "Wrong username or password.")
    print(red("  x ") + "Too many wrong tries.")
    return False


def admin_console():
    if not admin_login():
        return
    while True:
        c = _admin_db()
        try:
            rows = c.execute(
                "SELECT us.id, us.username, us.created, "
                "(SELECT COUNT(*) FROM files WHERE owner_id=us.id) AS nf, "
                "(SELECT COALESCE(SUM(size),0) FROM files WHERE owner_id=us.id) AS sz "
                "FROM users us ORDER BY us.id").fetchall()
        finally:
            c.close()
        print()
        print(bgreen("  ALL ACCOUNTS (%d)" % len(rows)))
        if not rows:
            print(dgreen("  No accounts yet."))
        for n, r in enumerate(rows, 1):
            print(green("  %3d) " % n) + white("%-24s" % r["username"]) +
                  dgreen(" %d files, %s, joined %s" % (r["nf"], _fmt_bytes(r["sz"]),
                                                       time.strftime("%Y-%m-%d", time.localtime(r["created"])))))
        print(dgreen("  Type a number to DELETE that account  |  R = refresh  |  Q = leave admin console"))
        try:
            raw = input(green("  admin> ")).strip().lower()
        except EOFError:
            return
        if raw in ("q", "quit", "exit", "0"):
            print(dgreen("  Left the admin console."))
            return
        if raw in ("", "r"):
            continue
        if not raw.isdigit() or not (1 <= int(raw) <= len(rows)):
            print(red("  x ") + "Type a number from the list, R or Q.")
            continue
        r = rows[int(raw) - 1]
        if ask_yes_no("Delete account '%s' and all %d of its files? This cannot be undone." % (r["username"], r["nf"]), False):
            admin_delete_user(r["id"])
            print(green("  \u2713 ") + "Deleted account %s." % r["username"])
        else:
            print(dgreen("  Cancelled."))


def serve_forever(host, port, errors):
    try:
        try:
            from waitress import serve
            try:
                # cloudflared connects from localhost; trust its X-Forwarded-* headers
                # so HTTPS (Secure cookies) and the real client IP are detected.
                serve(app, host=host, port=port, threads=10, channel_timeout=300, ident="nexora",
                      trusted_proxy="127.0.0.1",
                      trusted_proxy_headers={"x-forwarded-for", "x-forwarded-proto", "x-forwarded-host"},
                      clear_untrusted_proxy_headers=True)
            except TypeError:  # very old waitress without these options
                serve(app, host=host, port=port, threads=10, channel_timeout=300)
        except ImportError:
            print(yellow("  ! waitress not installed - using Flask's slower server. Run: pip install waitress"))
            app.run(host=host, port=port, threaded=True, debug=False, use_reloader=False)
    except Exception as e:
        errors.append(e)


def main():
    argv = sys.argv[1:]
    host = os.environ.get("HOST", "127.0.0.1")
    print_header()
    port = resolve_port(host, argv)                     # 1. ask for a custom port (first run)

    def _term(_sig, _frm):               # `kill` / closing the session also stops the tunnel cleanly
        raise KeyboardInterrupt()
    try:
        signal.signal(signal.SIGTERM, _term)
    except (ValueError, OSError, AttributeError):
        pass

    errors = []                                         # 2. start the local server
    srv = threading.Thread(target=serve_forever, args=(host, port, errors), daemon=True)
    srv.start()
    ready = False
    for _ in range(150):
        if not srv.is_alive():
            break
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            ready = True
            break
        except OSError:
            time.sleep(0.1)
    if not ready:
        print(red("  x ") + "The server could not start: %s" % (errors[0] if errors else "unknown error"))
        sys.exit(1)
    print(green("  \u2713 ") + "Local server started   " + white("http://127.0.0.1:%d" % port))
    print(dgreen("    Data folder: %s   |   Accounts: %d" % (DATA_DIR, _users_in(DATA_DIR))))
    print()

    if "--no-tunnel" in argv or os.environ.get("NO_TUNNEL"):   # 3. ask Y/N for the Cloudflare tunnel
        use_tunnel = False
    elif sys.stdin.isatty():
        use_tunnel = ask_yes_no("Start Cloudflare tunnel (public link)?", True)
    else:
        use_tunnel = True
    if use_tunnel:
        threading.Thread(target=tunnel_worker, args=(port,), daemon=True).start()
    else:
        print(dgreen("  - Tunnel skipped. Server works only on this phone."))
    try:
        if sys.stdin.isatty():
            time.sleep(0.3)
            print(dgreen("  Type  1  + Enter = Admin console      |      Ctrl+C = stop the server"))
            while srv.is_alive():
                try:
                    cmd = input("").strip()
                except EOFError:
                    break
                if cmd == "1":
                    admin_console()
                    print(dgreen("  Type  1  + Enter = Admin console      |      Ctrl+C = stop the server"))
                elif cmd:
                    print(dgreen("  Type 1 for the Admin console."))
        while srv.is_alive():
            srv.join(0.5)
        if errors:
            print(red("  x ") + "Server stopped: %s" % errors[0])
    except KeyboardInterrupt:
        pass
    finally:
        _stop.set()
        proc = _tunnel_proc[0]
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        print("\n" + bgreen("  Stopped. Bye!"))


if __name__ == "__main__":
    main()

"""Utenti, famiglie e sessioni (app.db). Il super-admin crea le famiglie e i loro utenti."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

BASE = Path(__file__).parent
DB = Path(os.environ.get("APP_DB", BASE / "app.db"))
SESSION_DAYS = 30
MIN_PASSWORD = 10
USERNAME = re.compile(r"^[A-Za-z0-9._-]{3,30}$")
FAMILY_ID = re.compile(r"^[a-z0-9-]{1,40}$")
DEFAULT_SETTINGS = {"alerts": True, "new_low": False}
DEFAULT_FAMILY = ("famiglia", "Famiglia")  # dove finiscono i viaggi creati prima delle famiglie


class AuthError(ValueError):
    """Errore da mostrare all'utente (messaggio in italiano)."""


class Locked(AuthError):
    """Troppi tentativi di accesso falliti."""


def connect():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init():
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS families (id TEXT PRIMARY KEY, name TEXT NOT NULL, settings TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, pw TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('admin','member')),
            family_id TEXT REFERENCES families(id), created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS push_subs (
            endpoint TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            p256dh TEXT NOT NULL, auth TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS alert_state (trip_id TEXT PRIMARY KEY, notified_price INTEGER, low_price INTEGER);
        """)


# --- password -------------------------------------------------------------------------------------

def hash_password(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def check_password(pw, stored):
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


DUMMY = hash_password("dummy-per-tempi-uguali")


def validate_password(pw):
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        raise AuthError(f"la password deve avere almeno {MIN_PASSWORD} caratteri")
    if len(pw) > 200:
        raise AuthError("password troppo lunga")


# --- famiglie e utenti ------------------------------------------------------------------------------

def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", re.sub(r"[̀-ͯ]", "", __import__("unicodedata").normalize("NFD", name.lower()))).strip("-")
    return s[:30] or "famiglia"


def create_family(name, fid=None):
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise AuthError("nome famiglia non valido")
    fid = fid or slugify(name)
    if not FAMILY_ID.match(fid):
        raise AuthError("id famiglia non valido")
    with connect() as con:
        if con.execute("SELECT 1 FROM families WHERE id=?", (fid,)).fetchone():
            raise AuthError("esiste già una famiglia con questo nome")
        con.execute("INSERT INTO families (id, name, settings) VALUES (?,?,?)", (fid, name, json.dumps(DEFAULT_SETTINGS)))
    return fid


def ensure_family(fid, name=None):
    with connect() as con:
        if not con.execute("SELECT 1 FROM families WHERE id=?", (fid,)).fetchone():
            con.execute("INSERT INTO families (id, name, settings) VALUES (?,?,?)",
                        (fid, name or (DEFAULT_FAMILY[1] if fid == DEFAULT_FAMILY[0] else fid.replace("-", " ").title()), json.dumps(DEFAULT_SETTINGS)))


def families():
    with connect() as con:
        return [dict(r, settings=family_settings_from(r["settings"])) for r in con.execute("SELECT * FROM families ORDER BY name")]


def family_settings_from(raw):
    try:
        return {**DEFAULT_SETTINGS, **json.loads(raw or "{}")}
    except ValueError:
        return dict(DEFAULT_SETTINGS)


def family_settings(fid):
    with connect() as con:
        r = con.execute("SELECT settings FROM families WHERE id=?", (fid,)).fetchone()
    return family_settings_from(r["settings"] if r else None)


def save_family_settings(fid, alerts, new_low):
    with connect() as con:
        con.execute("UPDATE families SET settings=? WHERE id=?", (json.dumps({"alerts": bool(alerts), "new_low": bool(new_low)}), fid))


def delete_family(fid):
    import config  # evita import circolare all'avvio
    with connect() as con:
        if con.execute("SELECT 1 FROM users WHERE family_id=?", (fid,)).fetchone():
            raise AuthError("la famiglia ha ancora degli utenti: eliminali prima")
        if any(t.get("family") == fid for t in config.load()["trips"]):
            raise AuthError("la famiglia ha ancora dei viaggi: eliminali prima")
        con.execute("DELETE FROM families WHERE id=?", (fid,))


def create_user(username, password, role="member", family_id=None):
    if not USERNAME.match(username or ""):
        raise AuthError("nome utente: da 3 a 30 caratteri tra lettere, numeri, punto, trattino")
    validate_password(password)
    if role not in ("admin", "member"):
        raise AuthError("ruolo non valido")
    if role == "member" and not family_id:
        raise AuthError("un utente normale deve appartenere a una famiglia")
    with connect() as con:
        if family_id and not con.execute("SELECT 1 FROM families WHERE id=?", (family_id,)).fetchone():
            raise AuthError("famiglia inesistente")
        if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise AuthError("nome utente già in uso")
        cur = con.execute("INSERT INTO users (username, pw, role, family_id, created) VALUES (?,?,?,?,datetime('now'))",
                          (username, hash_password(password), role, family_id or None))
        return cur.lastrowid


def users():
    with connect() as con:
        return [dict(r) for r in con.execute(
            "SELECT u.id, u.username, u.role, u.family_id, f.name AS family_name, "
            "(SELECT COUNT(*) FROM push_subs p WHERE p.user_id=u.id) AS devices "
            "FROM users u LEFT JOIN families f ON f.id=u.family_id ORDER BY u.username")]


def set_password(user_id, password):
    validate_password(password)
    with connect() as con:
        con.execute("UPDATE users SET pw=? WHERE id=?", (hash_password(password), user_id))
        con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))  # le sessioni aperte decadono


def delete_user(user_id, by_user_id):
    if user_id == by_user_id:
        raise AuthError("non puoi eliminare te stesso")
    with connect() as con:
        r = con.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
        if r and r["role"] == "admin" and con.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0] <= 1:
            raise AuthError("deve restare almeno un super-admin")
        con.execute("DELETE FROM users WHERE id=?", (user_id,))


def has_users():
    with connect() as con:
        return con.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


# --- login, sessioni e limite ai tentativi -----------------------------------------------------------

_fails = {}  # chiave (ip o utente) -> istanti degli ultimi errori
MAX_FAILS, WINDOW = 5, 600


def _locked(keys):
    now = time.time()
    wait = 0
    for k in keys:
        _fails[k] = [t for t in _fails.get(k, []) if now - t < WINDOW]
        if len(_fails[k]) >= MAX_FAILS:
            wait = max(wait, int(WINDOW - (now - _fails[k][0])) + 1)
    return wait


def login(username, password, ip):
    keys = (f"ip:{ip}", f"u:{(username or '').lower()}")
    wait = _locked(keys)
    if wait:
        raise Locked(f"troppi tentativi, riprova tra {wait // 60 + 1} minuti")
    with connect() as con:
        u = con.execute("SELECT * FROM users WHERE username=?", (username or "",)).fetchone()
    ok = check_password(password or "", u["pw"] if u else DUMMY) and u is not None  # tempo uguale se l'utente non esiste
    if not ok:
        for k in keys:
            _fails.setdefault(k, []).append(time.time())
        raise AuthError("nome utente o password errati")
    for k in keys:
        _fails.pop(k, None)
    return new_session(u["id"])


def new_session(user_id):
    token = secrets.token_urlsafe(32)
    with connect() as con:
        con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        con.execute("INSERT INTO sessions (token, user_id, expires) VALUES (?,?,?)",
                    (hashlib.sha256(token.encode()).hexdigest(), user_id, time.time() + SESSION_DAYS * 86400))
    return token


def password_ok(user_id, password):
    with connect() as con:
        r = con.execute("SELECT pw FROM users WHERE id=?", (user_id,)).fetchone()
    return bool(r) and check_password(password or "", r["pw"])


def session_user(token):
    if not token:
        return None
    with connect() as con:
        r = con.execute("SELECT u.id, u.username, u.role, u.family_id, f.name AS family_name FROM sessions s "
                        "JOIN users u ON u.id=s.user_id LEFT JOIN families f ON f.id=u.family_id "
                        "WHERE s.token=? AND s.expires > ?", (hashlib.sha256(token.encode()).hexdigest(), time.time())).fetchone()
    return dict(r) if r else None


def logout(token):
    with connect() as con:
        con.execute("DELETE FROM sessions WHERE token=?", (hashlib.sha256((token or "").encode()).hexdigest(),))


# --- sottoscrizioni push ----------------------------------------------------------------------------

def save_subscription(user_id, endpoint, p256dh, auth):
    if not (isinstance(endpoint, str) and endpoint.startswith("https://") and len(endpoint) < 1000
            and isinstance(p256dh, str) and isinstance(auth, str) and len(p256dh) < 200 and len(auth) < 100):
        raise AuthError("sottoscrizione non valida")
    with connect() as con:
        con.execute("INSERT INTO push_subs (endpoint, user_id, p256dh, auth, created) VALUES (?,?,?,?,datetime('now')) "
                    "ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id, p256dh=excluded.p256dh, auth=excluded.auth",
                    (endpoint, user_id, p256dh, auth))


def delete_subscription(endpoint, user_id=None):
    with connect() as con:
        if user_id is None:
            con.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,))
        else:
            con.execute("DELETE FROM push_subs WHERE endpoint=? AND user_id=?", (endpoint, user_id))


def subscriptions(family_id=None, user_id=None):
    q, a = "SELECT p.* FROM push_subs p JOIN users u ON u.id=p.user_id", []
    if family_id:
        q += " WHERE u.family_id=?"; a.append(family_id)
    elif user_id:
        q += " WHERE u.id=?"; a.append(user_id)
    with connect() as con:
        return [dict(r) for r in con.execute(q, a)]

#!/usr/bin/env python3
"""Sito dei prezzi voli: accesso con utenti e famiglie, report, gestione viaggi, avvisi push, PWA.

Avvio: .venv/bin/python server.py  ->  http://127.0.0.1:8765
Variabili: PORT, BIND, ALLOWED_HOSTS (nomi host dietro un virtualhost), COOKIE_SECURE=1 (dietro HTTPS), APP_DB.
Il primo super-admin si crea da terminale:  .venv/bin/python manage.py createadmin NOME
"""
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import auth
import config
import push
import report

BASE = Path(__file__).parent
WEB = BASE / "web"
PORT = int(os.environ.get("PORT", 8765))
BIND = os.environ.get("BIND", "127.0.0.1")
SECURE = os.environ.get("COOKIE_SECURE") == "1"
COOKIE = "sf_session"
# nomi host aggiuntivi consentiti, es. dietro un virtualhost: ALLOWED_HOSTS=voli.local
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"} | {h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()}
ORIGINS = {f"{scheme}://{h}" for h in HOSTS for scheme in ("http", "https")}
STATIC = {"/sw.js": "application/javascript", "/manifest.webmanifest": "application/manifest+json"}
ICON = re.compile(r"^/icons/([a-z0-9-]+\.png)$")

lock = threading.Lock()
state = {"running": False, "only": None, "started": None, "finished": None, "returncode": None}


def _run(only):
    cmd = [sys.executable, "scraper.py"] + list(only or [])
    with open(BASE / "scraper.log", "a") as log:
        rc = subprocess.run(cmd, cwd=BASE, stdout=log, stderr=log).returncode
        subprocess.run([sys.executable, "report.py"], cwd=BASE, stdout=log, stderr=log)
        subprocess.run([sys.executable, "push.py"], cwd=BASE, stdout=log, stderr=log)  # avvisi di prezzo
    with lock:
        state.update(running=False, finished=time.time(), returncode=rc)


def start_run(only=None):
    with lock:
        if state["running"]:
            return False
        state.update(running=True, only=only, started=time.time(), finished=None, returncode=None)
    threading.Thread(target=_run, args=(only,), daemon=True).start()
    return True


def migrate():
    """Primo avvio dopo l'introduzione delle famiglie: i viaggi senza famiglia vanno in «Famiglia»."""
    auth.init()
    cfg = config.load()
    if any("family" not in t for t in cfg["trips"]):
        for t in cfg["trips"]:
            t.setdefault("family", auth.DEFAULT_FAMILY[0])
        config.save(cfg)
    for t in cfg["trips"]:
        auth.ensure_family(t["family"])


def scope(user):
    """Famiglia di cui l'utente vede i viaggi; None = tutti (super-admin senza famiglia)."""
    return None if user["role"] == "admin" and not user["family_id"] else user["family_id"]


def me(user):
    fam = user["family_id"]
    return {"username": user["username"], "role": user["role"], "family": fam, "family_name": user["family_name"],
            "can_edit": bool(fam), "settings": auth.family_settings(fam) if fam else None}


def family_variant_ids(user):
    s = scope(user)
    return [v["id"] for t in config.load()["trips"] if s is None or t.get("family") == s for v in t["variants"]]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json", headers=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text") or "json" in ctype else ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj, headers=None):
        self._send(code, json.dumps(obj, ensure_ascii=False), headers=headers)

    def _host_ok(self):
        # blocca DNS rebinding e richieste da altri siti
        return self.headers.get("Host") in HOSTS

    def _token(self):
        c = SimpleCookie(self.headers.get("Cookie") or "")
        return c[COOKIE].value if COOKIE in c else None

    def _user(self):
        return auth.session_user(self._token())

    def _ip(self):
        peer = self.client_address[0]
        xff = self.headers.get("X-Forwarded-For")
        if peer in ("127.0.0.1", "::1") and xff:  # dietro Apache: l'ultimo valore lo aggiunge lui
            return xff.split(",")[-1].strip()
        return peer

    def _set_cookie(self, token, max_age):
        return [("Set-Cookie", f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}" + ("; Secure" if SECURE else ""))]

    def _static(self, path):
        if path in STATIC:
            return self._send(200, (WEB / path[1:]).read_bytes(), STATIC[path])
        m = ICON.match(path)
        if m and (WEB / "icons" / m.group(1)).is_file():
            return self._send(200, (WEB / "icons" / m.group(1)).read_bytes(), "image/png",
                              [("Cache-Control", "public, max-age=86400")])
        return False

    def do_GET(self):
        if not self._host_ok():
            return self._json(403, {"error": "host non consentito"})
        path = self.path.split("?")[0]
        if self._static(path) is not False:
            return
        user = self._user()
        if path in ("/", "/report.html"):
            if not user:
                return self._send(200, (WEB / "login.html").read_text(), "text/html")
            return self._send(200, report.build_html(editable=True, me=me(user), family=scope(user)), "text/html")
        if not user:
            return self._json(401, {"error": "accesso richiesto"})
        if path == "/api/me":
            return self._json(200, me(user))
        if path == "/api/run":
            with lock:
                return self._json(200, dict(state))
        if path == "/api/push/key":
            return self._json(200, {"key": push.public_key()})
        if path == "/api/admin/data" and user["role"] == "admin":
            return self._json(200, {"families": auth.families(), "users": auth.users(), "me": user["id"]})
        self._json(404, {"error": "non trovato"})

    def do_POST(self):
        if not self._host_ok():
            return self._json(403, {"error": "host non consentito"})
        origin = self.headers.get("Origin")
        if (origin and origin not in ORIGINS) or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json(403, {"error": "richiesta non consentita"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > 256_000:
            return self._json(413, {"error": "richiesta troppo grande"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json(400, {"error": "JSON non valido"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "richiesta non valida"})
        path = self.path.split("?")[0]
        try:
            return self._post(path, body)
        except auth.Locked as e:
            return self._json(429, {"error": str(e)})
        except auth.AuthError as e:
            return self._json(400, {"error": str(e)})
        except (ValueError, KeyError, TypeError) as e:
            return self._json(400, {"error": f"richiesta non valida: {e}"})

    def _post(self, path, body):
        if path == "/api/login":
            try:
                token = auth.login(str(body.get("username", ""))[:60], str(body.get("password", ""))[:200], self._ip())
            except auth.Locked:
                raise
            except auth.AuthError as e:
                return self._json(401, {"error": str(e)})
            return self._json(200, {"ok": True}, self._set_cookie(token, auth.SESSION_DAYS * 86400))
        if path == "/api/logout":
            auth.logout(self._token())
            return self._json(200, {"ok": True}, self._set_cookie("", 0))
        user = self._user()
        if not user:
            return self._json(401, {"error": "accesso richiesto"})
        fam = user["family_id"]

        if path == "/api/config":  # i viaggi della propria famiglia; quelli delle altre restano come sono
            if not fam:
                return self._json(403, {"error": "serve una famiglia per gestire i viaggi"})
            full = config.load()
            mine = body.get("trips")
            if not isinstance(mine, list):
                return self._json(400, {"error": "trips mancante"})
            others = [t for t in full["trips"] if t.get("family") != fam]
            taken = {t["id"] for t in others}
            for t in mine:
                if not isinstance(t, dict) or t.get("id") in taken:
                    return self._json(400, {"error": "id viaggio già usato"})
                t["family"] = fam
            config.save(dict(full, trips=others + mine))
            return self._json(200, {"ok": True})

        if path == "/api/bought":  # data di acquisto dei biglietti; senza data la cancella
            full = config.load()
            v = next((v for t in full["trips"] if fam and t.get("family") == fam
                      for v in t["variants"] if v["id"] == body.get("id")), None)
            if v is None:
                return self._json(400, {"error": "volo non trovato"})
            if body.get("date"):
                v["bought_on"] = body["date"]
            else:
                v.pop("bought_on", None)
            config.save(full)  # controlla anche il formato della data
            return self._json(200, {"ok": True})

        if path == "/api/settings":  # avvisi della famiglia
            if not fam:
                return self._json(403, {"error": "serve una famiglia"})
            th = body.get("thresholds") or {}
            full = config.load()
            for t in full["trips"]:
                if t.get("family") == fam and t["id"] in th:
                    v = th[t["id"]]
                    if v in (None, ""):
                        t.pop("alert_below", None)
                    else:
                        t["alert_below"] = int(v)
            config.save(full)
            auth.save_family_settings(fam, body.get("alerts", True), body.get("new_low", False))
            return self._json(200, {"ok": True})

        if path == "/api/password":
            if not auth.password_ok(user["id"], str(body.get("current", ""))):
                return self._json(400, {"error": "la password attuale non è corretta"})
            auth.set_password(user["id"], body.get("new"))
            return self._json(200, {"ok": True}, self._set_cookie(auth.new_session(user["id"]), auth.SESSION_DAYS * 86400))

        if path == "/api/run":
            only = body.get("only")
            if isinstance(only, str):
                only = [only]
            allowed = set(family_variant_ids(user))
            if only is None:
                only = None if scope(user) is None else sorted(allowed)
                if only == []:
                    return self._json(400, {"error": "nessun volo da rilevare"})
            elif not (isinstance(only, list) and 0 < len(only) <= 200 and all(isinstance(x, str) and x in allowed for x in only)):
                return self._json(400, {"error": "id non valido"})
            return self._json(200, {"started": start_run(only)})

        if path == "/api/push/subscribe":
            keys = body.get("keys") or {}
            auth.save_subscription(user["id"], body.get("endpoint"), keys.get("p256dh"), keys.get("auth"))
            return self._json(200, {"ok": True})
        if path == "/api/push/unsubscribe":
            auth.delete_subscription(body.get("endpoint"), user["id"])
            return self._json(200, {"ok": True})
        if path == "/api/push/test":
            subs = auth.subscriptions(user_id=user["id"])
            n = push.send(subs, {"title": "Scraperflight", "body": "Le notifiche funzionano su questo dispositivo.", "tag": "test", "url": "/"})
            return self._json(200, {"sent": n, "devices": len(subs)})

        if path.startswith("/api/admin/"):
            if user["role"] != "admin":
                return self._json(403, {"error": "solo il super-admin"})
            if path == "/api/admin/family":
                return self._json(200, {"id": auth.create_family(body.get("name"))})
            if path == "/api/admin/family/delete":
                auth.delete_family(str(body.get("id", "")))
                return self._json(200, {"ok": True})
            if path == "/api/admin/user":
                auth.create_user(str(body.get("username", "")), body.get("password"), body.get("role", "member"), body.get("family_id") or None)
                return self._json(200, {"ok": True})
            if path == "/api/admin/user/delete":
                auth.delete_user(int(body.get("id")), user["id"])
                return self._json(200, {"ok": True})
            if path == "/api/admin/user/password":
                auth.set_password(int(body.get("id")), body.get("password"))
                return self._json(200, {"ok": True})
        self._json(404, {"error": "non trovato"})


if __name__ == "__main__":
    migrate()
    if not auth.has_users():
        print("Nessun utente: crea il super-admin con  .venv/bin/python manage.py createadmin NOME")
    print(f"Sito su http://{BIND}:{PORT}  (Ctrl+C per fermare)")
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()

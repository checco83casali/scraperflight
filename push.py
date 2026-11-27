#!/usr/bin/env python3
"""Notifiche push e avvisi di prezzo: dopo ogni rilevazione avvisa le famiglie i cui viaggi scendono sotto la soglia.

Uso: python push.py   (controlla gli avvisi con i dati dell'ultima rilevazione; lo lanciano server.py e run_daily.sh)
"""
import base64
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import auth
import config
import report

BASE = Path(__file__).parent
KEY = BASE / "vapid_private.pem"
MAX_AGE = timedelta(days=2)  # rilevazioni più vecchie non fanno scattare avvisi


def _vapid():
    from py_vapid import Vapid01
    if KEY.exists():
        return Vapid01.from_file(str(KEY))
    v = Vapid01()
    v.generate_keys()
    v.save_key(str(KEY))
    os.chmod(KEY, 0o600)
    return v


def public_key():
    """Chiave pubblica VAPID in base64url, quella che il browser usa per iscriversi."""
    from cryptography.hazmat.primitives import serialization
    raw = _vapid().public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _subject():
    """Contatto del mittente richiesto dai servizi push (Apple lo controlla): PUSH_SUBJECT o il nome del sito."""
    sub = os.environ.get("PUSH_SUBJECT", "").strip()
    if sub.startswith(("https://", "mailto:")):
        return sub
    host = next((h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()), "")
    return f"https://{host}" if host else "mailto:admin@example.com"


def send(subs, payload):
    """Invia a ogni dispositivo. Restituisce quanti hanno ricevuto; elimina i dispositivi che non esistono più."""
    from pywebpush import WebPushException, webpush
    _vapid()
    sent = 0
    for s in subs:
        try:
            webpush({"endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}},
                    data=json.dumps(payload, ensure_ascii=False), vapid_private_key=str(KEY),
                    vapid_claims={"sub": _subject()}, timeout=10, ttl=86400)
            sent += 1
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            if code in (404, 410):
                auth.delete_subscription(s["endpoint"])
            else:
                print(f"push non inviato ({code}): {e}", file=sys.stderr)
        except Exception as e:
            print(f"push non inviato: {e}", file=sys.stderr)
    return sent


def eur(n):
    return f"{n:,}".replace(",", ".") + " €"


def _latest_best(rows, trip, now):
    """Offerta più economica tra le ultime rilevazioni (recenti) dei voli del viaggio, più il minimo precedente."""
    ids = {v["id"] for v in trip["variants"]}
    mine = [r for r in rows if r[2] in ids]
    last = {}
    for r in mine:
        last[r[2]] = max(last.get(r[2], ""), r[0])
    cutoff = (now - MAX_AGE).isoformat()
    fresh = {sid for sid, ts in last.items() if ts >= cutoff}
    cur = [r for r in mine if r[2] in fresh and r[0] == last[r[2]]]
    if not cur:
        return None, None
    best = min(cur, key=lambda r: r[5])
    newest = max(last[sid] for sid in fresh)
    older = [r[5] for r in mine if r[0] < newest]
    return best, (min(older) if older else None)


def check_alerts(now=None):
    now = now or datetime.now()
    rows = report.read_rows()
    sent_total = 0
    for trip in config.load()["trips"]:
        thr, fam = trip.get("alert_below"), trip.get("family")
        if not fam:
            continue
        cfg = auth.family_settings(fam)
        if not cfg["alerts"]:
            continue
        best, prev_min = _latest_best(rows, trip, now)
        if best is None:
            continue
        price = best[5]
        with auth.connect() as con:
            st = con.execute("SELECT * FROM alert_state WHERE trip_id=?", (trip["id"],)).fetchone()
        notified, low = (st["notified_price"], st["low_price"]) if st else (None, None)
        reason = None
        if thr and price <= thr:
            if notified is None or price < notified:
                reason = f"sotto la soglia di {eur(thr)}"
            new_notified = price if reason else notified
        else:
            new_notified = None  # tornato sopra la soglia: il prossimo calo avvisa di nuovo
        new_low = low
        if cfg["new_low"] and prev_min is not None and price < prev_min and (low is None or price < low):
            reason = reason or "nuovo prezzo minimo"
            new_low = price
        with auth.connect() as con:
            con.execute("INSERT INTO alert_state (trip_id, notified_price, low_price) VALUES (?,?,?) "
                        "ON CONFLICT(trip_id) DO UPDATE SET notified_price=excluded.notified_price, low_price=excluded.low_price",
                        (trip["id"], new_notified, new_low))
        if not reason:
            continue
        out = datetime.fromisoformat(best[3]).strftime("%d/%m")
        ret = datetime.fromisoformat(best[4]).strftime("%d/%m")
        payload = {"title": f"{trip['title']}: {eur(price)}", "tag": f"trip-{trip['id']}",
                   "body": f"{reason} · {best[6]} · {out} → {ret}", "url": f"/#{trip['id']}/{best[2]}"}
        n = send(auth.subscriptions(family_id=fam), payload)
        sent_total += n
        print(f"{trip['id']}: {reason}, {eur(price)} → {n} dispositivi")
    return sent_total


if __name__ == "__main__":
    auth.init()
    check_alerts()

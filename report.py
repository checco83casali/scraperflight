#!/usr/bin/env python3
"""Genera report.html (viaggi → varianti) e prices.csv a partire da prices.db e config.json."""
import csv
import json
import re
import sqlite3
from pathlib import Path

import config

BASE = Path(__file__).parent
COLUMNS = ("checked_at", "trip_id", "search_id", "out_date", "ret_date", "price_total", "airlines", "stops",
           "route", "departure", "ret_departure", "ret_arrival", "ret_route", "kind", "out_price", "ret_price")


def read_rows():
    try:
        with sqlite3.connect(BASE / "prices.db") as con:
            return con.execute(f"SELECT {','.join(COLUMNS)} FROM prices ORDER BY checked_at, price_total").fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        return []  # prima installazione: nessuna rilevazione ancora


def read_attempts():
    """Offerte trovate nei tentativi di ogni volo, dal più recente (assente se mai rilevato)."""
    out = {}
    try:
        with sqlite3.connect(BASE / "prices.db") as con:
            for sid, found in con.execute("SELECT search_id, found FROM attempts ORDER BY checked_at DESC"):
                out.setdefault(sid, []).append(found)
    except sqlite3.OperationalError:  # tabella non ancora creata
        pass
    return out


def is_unavailable(attempts, has_rows):
    """Grigio se l'ultimo tentativo è vuoto. Se il volo aveva già offerte ne servono due vuoti di fila,
    per non scambiare un errore passeggero di Google con "nessun volo"."""
    return bool(attempts) and attempts[0] == 0 and (not has_rows or (len(attempts) > 1 and attempts[1] == 0))


def build_data(rows, family=None):
    """Con `family` solo i viaggi di quella famiglia (anche nella configurazione restituita)."""
    cfg = config.load()
    if family is not None:
        cfg = dict(cfg, trips=[t for t in cfg["trips"] if t.get("family") == family])
    attempts = read_attempts()
    trips = []
    for t in cfg["trips"]:
        variants = []
        for v in t["variants"]:
            variants.append({
                "id": v["id"], "label": v["label"],
                "out_from": v["out_from"], "out_to": v["out_to"], "ret_from": v["ret_from"], "ret_to": v["ret_to"],
                "separate": not (v["out_from"] == v["ret_to"] and v["out_to"] == v["ret_from"]),
                "dates": v["dates"],
                "bought_on": v.get("bought_on"),
                "unavailable": is_unavailable(attempts.get(v["id"], []), any(r[2] == v["id"] for r in rows)),
                "rows": [dict(zip(COLUMNS, r)) for r in rows if r[2] == v["id"]],
            })
        trips.append({"id": t["id"], "title": t["title"], "adults": t["adults"], "children": t["children"],
                      "pax": t["adults"] + t["children"], "alert_below": t.get("alert_below"), "variants": variants})
    return trips, cfg


def js(obj):
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def build_html(editable=False, me=None, family=None):
    """me: dati dell'utente collegato (None = report statico); family: limita ai viaggi di una famiglia."""
    trips, cfg = build_data(read_rows(), family)
    template = (BASE / "web" / "app.html").read_text()  # frontend: file a parte in web/
    values = {"__DATA__": js(trips), "__CONFIG__": js(cfg) if editable else "null",
              "__EDITABLE__": "true" if editable else "false", "__ME__": js(me)}
    return re.sub("__DATA__|__CONFIG__|__EDITABLE__|__ME__", lambda m: values[m.group(0)], template)  # un solo passaggio: i dati non vengono rielaborati


def main():
    rows = read_rows()
    with open(BASE / "prices.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(rows)
    (BASE / "report.html").write_text(build_html(editable=False))
    print(f"{len(rows)} righe -> report.html, prices.csv")


if __name__ == "__main__":
    main()

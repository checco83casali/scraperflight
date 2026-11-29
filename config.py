"""Configurazione dei viaggi da monitorare, salvata in config.json (modificabile dalla GUI di server.py)."""
import json
import os
import re
from datetime import date
from pathlib import Path

PATH = Path(__file__).parent / "config.json"
SLUG = re.compile(r"^[a-z0-9-]{1,40}$")
AIRPORT = re.compile(r"^[A-Z]{3}$")
AIRLINE = re.compile(r"^[A-Z0-9]{2}$")
DAY = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


def load():
    return json.loads(PATH.read_text())


def validate(cfg):
    """Solleva ValueError se la configurazione non è valida (i valori finiscono nelle query a Google)."""
    seen = set()
    if not isinstance(cfg.get("trips"), list):
        raise ValueError("trips mancante")
    for t in cfg["trips"]:
        if not SLUG.match(t.get("id", "")) or not str(t.get("title", "")).strip() or len(t["title"]) > 60:
            raise ValueError("viaggio non valido")
        if not (isinstance(t.get("adults"), int) and 1 <= t["adults"] <= 9
                and isinstance(t.get("children"), int) and 0 <= t["children"] <= 8
                and t["adults"] + t["children"] <= 9):
            raise ValueError("passeggeri non validi (massimo 9 in tutto)")
        if "family" in t and not SLUG.match(str(t["family"])):
            raise ValueError("famiglia non valida")
        if t.get("alert_below") is not None and not (isinstance(t["alert_below"], int) and 1 <= t["alert_below"] <= 1_000_000):
            raise ValueError("soglia di prezzo non valida")
        for v in t.get("variants", []):
            if not SLUG.match(v.get("id", "")) or v["id"] in seen:
                raise ValueError("id variante non valido o duplicato")
            seen.add(v["id"])
            if not str(v.get("label", "")).strip() or len(v["label"]) > 80:
                raise ValueError("nome volo non valido")
            b = v.get("bought_on")  # data di acquisto dei biglietti (facoltativa)
            if b is not None:
                if not (isinstance(b, str) and DAY.match(b)):
                    raise ValueError("data di acquisto non valida")
                date.fromisoformat(b)
            for k in ("out_from", "out_to", "ret_from", "ret_to"):
                if not AIRPORT.match(v.get(k, "")):
                    raise ValueError(f"aeroporto non valido: {k}")
            if not v.get("dates"):
                raise ValueError("serve almeno una coppia di date")
            for d in v["dates"]:
                out, ret = date.fromisoformat(d["out"]), date.fromisoformat(d["ret"])
                if ret < out:
                    raise ValueError("il ritorno è prima dell'andata")
                h = d.get("out_from_hour")
                if h is not None and not (isinstance(h, int) and 0 <= h <= 23):
                    raise ValueError("ora non valida")
            if not all(AIRLINE.match(a) for a in v.get("airlines", [])):
                raise ValueError("codice compagnia non valido")


def save(cfg):
    validate(cfg)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
    os.replace(tmp, PATH)

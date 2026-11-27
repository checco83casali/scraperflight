#!/usr/bin/env python3
"""Rileva i prezzi da Google Flights per i viaggi in config.json e li salva in SQLite.

Ogni variante è o un andata e ritorno (stessi aeroporti) oppure due tratte distinte di sola andata
(aeroporti diversi, "multi-city"): in quel caso il prezzo è la somma di due biglietti separati.
"""
import html
import re
import sqlite3
import sys
from datetime import date, datetime
from itertools import product
from pathlib import Path

import time

from fast_flights import FlightQuery, Passengers, create_query
from fast_flights.fetcher import URL
from fast_flights.parser import parse
from primp import Client

import config

BASE = Path(__file__).parent
DB = BASE / "prices.db"

CODES = {"easyJet": "U2", "Ryanair": "FR", "Vueling": "VY", "Air Arabia": "3O",
         "Royal Air Maroc": "AT", "Wizz Air": "W6", "Volotea": "V7", "Eurowings": "EW"}

COLUMNS = ("checked_at", "trip_id", "search_id", "out_date", "ret_date", "price_total", "airlines", "stops",
           "route", "departure", "ret_departure", "ret_arrival", "ret_route", "kind", "out_price", "ret_price")
MAX_COMBOS = 15  # combinazioni di tratte distinte da salvare per ogni coppia di date


class Blocked(Exception):
    """Google non ha restituito una pagina di risultati (limite di richieste, blocco, rete)."""


blocked_count = 0  # richieste fallite nel volo in corso: se non c'è nessun risultato non vuol dire "nessun volo"


_client = None


def client():
    global _client
    if _client is None:
        _client = Client(impersonate="chrome_145", impersonate_os="macos", referer=True, cookie_store=True)
    return _client


def reject_consent(page):
    """Schermata cookie di Google ("Prima di continuare"): invia il modulo «Rifiuta tutto» (solo cookie essenziali)."""
    for form in re.findall(r"<form[^>]*>.*?</form>", page, re.S):
        fields = {n: html.unescape(v) for n, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form)}
        if fields.get("set_eom") == "true":
            client().post("https://consent.google.com/save", data=fields)
            return True
    return False


cache = {}  # stessa ricerca ripetuta nello stesso giro (es. ritorni di una compagnia): una sola richiesta
requests_made = cache_hits = 0


def get_results(q):
    """Come fast_flights.get_flights, ma separa i fallimenti di Google dalle pagine valide senza voli."""
    global blocked_count, requests_made, cache_hits
    key = tuple(sorted(q.params().items()))
    if key in cache:
        cache_hits += 1
        return cache[key]
    requests_made += 1
    time.sleep(0.25)  # richieste più distanziate: meno rischio di limiti da parte di Google
    try:
        r = client().get(URL, params=q.params())
        if "consent.google.com" in str(r.url) and reject_consent(r.text):
            r = client().get(URL, params=q.params())
    except Exception as e:
        blocked_count += 1
        raise Blocked(str(e))
    title = r.text[r.text.find("<title>"):r.text.find("</title>")]
    if r.status_code != 200 or "Google" not in title:
        blocked_count += 1
        raise Blocked(f"HTTP {r.status_code}, pagina inattesa")
    try:
        cache[key] = list(parse(r.text))
    except Exception:  # pagina di risultati valida ma senza voli
        cache[key] = []
    return cache[key]


def hhmm(t):
    return f"{t[0]:02d}:{t[1] if len(t) > 1 else 0:02d}"


def route_of(legs):
    return " > ".join([legs[0].from_airport.code] + [s.to_airport.code for s in legs])


def stamp(f):
    d = f.flights[0].departure.date
    return f"{d[0]:04d}-{d[1]:02d}-{d[2]:02d} {hhmm(f.flights[0].departure.time)}"


def is_roundtrip(v):
    return v["out_from"] == v["ret_to"] and v["out_to"] == v["ret_from"]


def flight_key(f):
    return (f.price, tuple(f.airlines), f.flights[0].departure.date, f.flights[0].departure.time)


def collect(run, airlines_list, label):
    """Una ricerca generale più una per compagnia, perché Google mostra poche offerte per ricerca."""
    found = {}
    for airlines in [None] + [[a] for a in airlines_list]:
        try:
            results = list(run(airlines))
        except Exception as e:  # compagnia senza voli, blocco di Google, ecc.
            print(f"  {label} {airlines or 'generale'}: {e}", file=sys.stderr)
            continue
        for f in results:
            found[flight_key(f)] = f
    return list(found.values())


# --- andata e ritorno ---------------------------------------------------------------------------

def search_roundtrip(v, pax, d, airlines):
    return get_results(create_query(
        flights=[
            FlightQuery(date=d["out"], from_airport=v["out_from"], to_airport=v["out_to"], airlines=airlines,
                        earliest_departure_hour=d.get("out_from_hour")),
            FlightQuery(date=d["ret"], from_airport=v["ret_from"], to_airport=v["ret_to"], airlines=airlines),
        ],
        trip="round-trip", passengers=pax, currency=config.load()["currency"], language="it"))


def pair_returns(v, pax, d, out, currency):
    """Per un'offerta di andata, prezzo A/R con ciascun volo di ritorno della stessa compagnia."""
    codes = [CODES[a] for a in out.airlines if a in CODES]
    if len(codes) != len(out.airlines):
        return []
    out_hour = out.flights[0].departure.time[0]
    try:
        returns = get_results(create_query(
            flights=[FlightQuery(date=d["ret"], from_airport=v["ret_from"], to_airport=v["ret_to"], airlines=codes)],
            trip="one-way", passengers=pax, currency=currency, language="it"))
    except Exception as e:
        print(f"  ritorni {codes}: {e}", file=sys.stderr)
        return []
    pairs = []
    for ret in returns:
        ret_hour = ret.flights[0].departure.time[0]
        try:
            res = get_results(create_query(
                flights=[
                    FlightQuery(date=d["out"], from_airport=v["out_from"], to_airport=v["out_to"], airlines=codes,
                                earliest_departure_hour=out_hour, latest_departure_hour=out_hour),
                    FlightQuery(date=d["ret"], from_airport=v["ret_from"], to_airport=v["ret_to"], airlines=codes,
                                earliest_departure_hour=ret_hour, latest_departure_hour=ret_hour),
                ],
                trip="round-trip", passengers=pax, currency=currency, language="it"))
        except Exception as e:
            print(f"  coppia {out_hour}h/{ret_hour}h {codes}: {e}", file=sys.stderr)
            continue
        match = [r for r in res if r.airlines == out.airlines
                 and r.flights[0].departure.time == out.flights[0].departure.time]
        if match:
            pairs.append((min(r.price for r in match), hhmm(ret.flights[0].departure.time),
                          hhmm(ret.flights[-1].arrival.time), route_of(ret.flights)))
    return pairs


def rows_roundtrip(v, pax, d, currency):
    label = f"{v['id']} {d['out']}"
    offers = collect(lambda a: search_roundtrip(v, pax, d, a), v["airlines"], label)
    rows = []
    for f in offers:
        base = dict(price_total=f.price, airlines=", ".join(f.airlines), stops=len(f.flights) - 1,
                    route=route_of(f.flights), departure=stamp(f), kind="round-trip")
        pairs = pair_returns(v, pax, d, f, currency)
        if pairs:
            rows += [dict(base, price_total=p, ret_departure=rd, ret_arrival=ra, ret_route=rr)
                     for p, rd, ra, rr in pairs]
        else:
            rows.append(dict(base, ret_departure=None, ret_arrival=None, ret_route=None))
    return rows + rows_mixed(v, pax, d, currency)


def rows_mixed(v, pax, d, currency):
    """Andata e ritorno con compagnie diverse: Google non li vende insieme, quindi due biglietti singoli sommati."""
    outs = oneway(v["out_from"], v["out_to"], d["out"], pax, v["airlines"], currency, d.get("out_from_hour"))
    rets = oneway(v["ret_from"], v["ret_to"], d["ret"], pax, v["airlines"], currency)
    combos = sorted((c for c in product(outs, rets) if set(c[0].airlines) != set(c[1].airlines)),
                    key=lambda c: c[0].price + c[1].price)[:MAX_COMBOS]
    return [dict(price_total=o.price + r.price, airlines=" + ".join(dict.fromkeys(o.airlines + r.airlines)),
                 stops=len(o.flights) - 1, route=route_of(o.flights), departure=stamp(o),
                 ret_departure=hhmm(r.flights[0].departure.time), ret_arrival=hhmm(r.flights[-1].arrival.time),
                 ret_route=route_of(r.flights), kind="separati", out_price=o.price, ret_price=r.price)
            for o, r in combos]


# --- due tratte distinte (multi-city) ------------------------------------------------------------

def oneway(frm, to, day, pax, airlines_list, currency, from_hour=None):
    def run(airlines):
        return get_results(create_query(
            flights=[FlightQuery(date=day, from_airport=frm, to_airport=to, airlines=airlines,
                                 earliest_departure_hour=from_hour)],
            trip="one-way", passengers=pax, currency=currency, language="it"))
    return collect(run, airlines_list, f"{frm}-{to} {day}")


def rows_separate(v, pax, d, currency):
    outs = oneway(v["out_from"], v["out_to"], d["out"], pax, v["airlines"], currency, d.get("out_from_hour"))
    rets = oneway(v["ret_from"], v["ret_to"], d["ret"], pax, v["airlines"], currency)
    combos = sorted(product(outs, rets), key=lambda c: c[0].price + c[1].price)[:MAX_COMBOS]
    rows = []
    for o, r in combos:
        names = list(dict.fromkeys(o.airlines + r.airlines))
        rows.append(dict(price_total=o.price + r.price, airlines=" + ".join(names), stops=len(o.flights) - 1,
                         route=route_of(o.flights), departure=stamp(o),
                         ret_departure=hhmm(r.flights[0].departure.time),
                         ret_arrival=hhmm(r.flights[-1].arrival.time), ret_route=route_of(r.flights),
                         kind="separati", out_price=o.price, ret_price=r.price))
    return rows


# --- database ---------------------------------------------------------------------------------

def init(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS prices (
            checked_at TEXT NOT NULL,
            price_total INTEGER NOT NULL,
            airlines TEXT NOT NULL,
            stops INTEGER NOT NULL,
            route TEXT NOT NULL,
            departure TEXT NOT NULL,
            ret_departure TEXT,
            ret_arrival TEXT,
            ret_route TEXT
        )"""
    )
    con.execute("CREATE TABLE IF NOT EXISTS attempts (checked_at TEXT NOT NULL, search_id TEXT NOT NULL, found INTEGER NOT NULL)")
    cols = {r[1] for r in con.execute("PRAGMA table_info(prices)")}
    for c in ("search_id", "out_date", "ret_date", "trip_id", "kind", "out_price", "ret_price"):
        if c not in cols:
            con.execute(f"ALTER TABLE prices ADD COLUMN {c} TEXT")
    # righe create prima dei viaggi/varianti: erano solo MXP-RAK e BLQ-BCN
    con.execute("UPDATE prices SET search_id='mxp-rak', out_date='2027-03-24', ret_date='2027-04-01' "
                "WHERE search_id IS NULL")
    con.execute("UPDATE prices SET trip_id='marocco' WHERE trip_id IS NULL AND search_id='mxp-rak'")
    con.execute("UPDATE prices SET trip_id='barcellona' WHERE trip_id IS NULL AND search_id='blq-bcn'")


def record_attempt(search_id, now, found):
    with sqlite3.connect(DB) as con:
        init(con)
        con.execute("INSERT INTO attempts VALUES (?, ?, ?)", (now, search_id, found))


def run_variant(trip, v, now, currency):
    global blocked_count
    blocked_count = 0
    pax = Passengers(adults=trip["adults"], children=trip["children"])
    rows = []
    for d in v["dates"]:
        if date.fromisoformat(d["out"]) < date.today():
            continue
        found = rows_roundtrip(v, pax, d, currency) if is_roundtrip(v) else rows_separate(v, pax, d, currency)
        rows += [dict(dict(out_price=None, ret_price=None), **r, checked_at=now, trip_id=trip["id"], search_id=v["id"], out_date=d["out"],
                      ret_date=d["ret"]) for r in found]
    if not rows and blocked_count:
        raise RuntimeError(f"Google non ha risposto correttamente ({blocked_count} richieste fallite): riprova tra qualche minuto")
    return rows


def main(only=None):
    cfg = config.load()
    now = datetime.now().isoformat(timespec="seconds")
    failed = False
    for trip in cfg["trips"]:
        for v in trip["variants"]:
            if only and v["id"] not in only:
                continue
            try:
                rows = run_variant(trip, v, now, cfg["currency"])
            except Exception as e:  # blocco di Google, rete assente, ecc.
                print(f"{v['id']}: errore nel recupero prezzi: {e}", file=sys.stderr)
                failed = True
                continue
            if not rows:
                print(f"{v['id']}: nessun risultato", file=sys.stderr)
                record_attempt(v["id"], now, 0)  # niente voli per questa soluzione: il report la mostra in grigio
                failed = True
                continue
            with sqlite3.connect(DB) as con:
                init(con)
                con.executemany(f"INSERT INTO prices ({','.join(COLUMNS)}) VALUES "
                                f"({','.join(':' + c for c in COLUMNS)})", rows)
            record_attempt(v["id"], now, len(rows))
            best = min(rows, key=lambda r: r["price_total"])
            print(f"{now} {trip['id']}/{v['id']}: {len(rows)} combinazioni, minimo {best['price_total']} "
                  f"{cfg['currency']} ({best['airlines']}, {best['out_date']} {best['departure'][11:]} / "
                  f"{best['ret_date']} {best['ret_departure'] or '?'})")
    print(f"richieste a Google: {requests_made} (evitate {cache_hits} ripetute)", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(set(sys.argv[1:]) or None))  # facoltativo: id dei voli da rilevare

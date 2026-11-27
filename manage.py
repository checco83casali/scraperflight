#!/usr/bin/env python3
"""Gestione da terminale: crea il primo super-admin, reimposta una password, elenca utenti e famiglie.

  .venv/bin/python manage.py createadmin NOME [--family ID]
  .venv/bin/python manage.py resetpw NOME
  .venv/bin/python manage.py list
"""
import getpass
import sys

import auth
import config


def ask_password():
    p1 = getpass.getpass("Password (minimo %d caratteri): " % auth.MIN_PASSWORD)
    if p1 != getpass.getpass("Ripeti la password: "):
        sys.exit("Le password non coincidono.")
    return p1


def main(argv):
    auth.init()
    for t in config.load()["trips"]:  # i viaggi senza famiglia vanno in «Famiglia»
        auth.ensure_family(t.get("family", auth.DEFAULT_FAMILY[0]))
    cmd = argv[0] if argv else ""
    if cmd == "createadmin" and len(argv) >= 2:
        fam = argv[argv.index("--family") + 1] if "--family" in argv else None
        if fam:
            auth.ensure_family(fam)
        try:
            auth.create_user(argv[1], ask_password(), "admin", fam)
        except auth.AuthError as e:
            sys.exit(f"Errore: {e}")
        print(f"Super-admin «{argv[1]}» creato." + (f" Famiglia: {fam}." if fam else ""))
    elif cmd == "resetpw" and len(argv) == 2:
        u = next((u for u in auth.users() if u["username"].lower() == argv[1].lower()), None)
        if not u:
            sys.exit("Utente non trovato.")
        try:
            auth.set_password(u["id"], ask_password())
        except auth.AuthError as e:
            sys.exit(f"Errore: {e}")
        print("Password cambiata; le sessioni aperte sono state chiuse.")
    elif cmd == "list":
        for f in auth.families():
            print(f"famiglia {f['id']}: {f['name']}")
        for u in auth.users():
            print(f"utente {u['username']} ({u['role']}) famiglia={u['family_id'] or '-'} dispositivi={u['devices']}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

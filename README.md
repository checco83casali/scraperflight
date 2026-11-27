# Scraperflight

Tiene d'occhio i prezzi dei voli su Google Flights: li rileva periodicamente, li salva in SQLite, li mostra in un sito con accesso per utenti e famiglie (installabile come PWA) e avvisa con una notifica push quando un viaggio scende sotto la soglia scelta.

Lo scraping dipende dalle pagine di Google: se cambiano, o se Google limita le richieste, le rilevazioni possono fallire.

## Requisiti

- Linux o macOS
- Python 3 con `venv` (in uso con Python 3.13)
- git

## Installazione

```bash
git clone https://github.com/checco83casali/scraperflight.git
cd scraperflight
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.json config.json
.venv/bin/python -c "import sqlite3, scraper; con = sqlite3.connect('prices.db'); scraper.init(con); con.commit()"
```

L'ultimo comando crea il database dei prezzi: senza, alla prima installazione il sito va in errore.

Crea il primo super-admin. L'opzione `--family` lo associa a una famiglia, necessaria per gestire i viaggi (solo minuscole, numeri e trattini):

```bash
.venv/bin/python manage.py createadmin NOME --family casa
```

La password deve avere almeno 10 caratteri.

## Avvio

```bash
.venv/bin/python server.py
```

Apri <http://127.0.0.1:8765>, accedi e aggiungi i viaggi dal sito.

Per una rilevazione completa da terminale (prezzi, report e avvisi):

```bash
./run_daily.sh
```

L'esito viene scritto in `scraper.log`.

## Variabili d'ambiente

| Variabile | Predefinito | A cosa serve |
|---|---|---|
| `PORT` | `8765` | porta del server |
| `BIND` | `127.0.0.1` | indirizzo di ascolto |
| `ALLOWED_HOSTS` | vuoto | altri nomi host accettati, separati da virgola (con la porta, se è nell'indirizzo) |
| `COOKIE_SECURE` | non attivo | impostare a `1` se il sito è dietro HTTPS |
| `APP_DB` | `app.db` | percorso del database di utenti e sessioni |
| `PUSH_SUBJECT` | primo host consentito | contatto per le notifiche push (`mailto:...` o `https://...`) |

## Avvio automatico con systemd (facoltativo)

Negli esempi sostituisci `UTENTE` e `/percorso/scraperflight`.

`/etc/systemd/system/scraperflight.service`, il sito:

```ini
[Unit]
Description=Scraperflight (sito)
After=network.target

[Service]
User=UTENTE
WorkingDirectory=/percorso/scraperflight
ExecStart=/percorso/scraperflight/.venv/bin/python server.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/scraperflight-daily.service`, la rilevazione:

```ini
[Unit]
Description=Scraperflight (rilevazione prezzi)

[Service]
Type=oneshot
User=UTENTE
ExecStart=/percorso/scraperflight/run_daily.sh
```

`/etc/systemd/system/scraperflight-daily.timer`, ogni 3 ore:

```ini
[Unit]
Description=Scraperflight (rilevazione ogni 3 ore)

[Timer]
OnCalendar=*-*-* 00/3:00:00
RandomizedDelaySec=600
Persistent=true

[Install]
WantedBy=timers.target
```

Attivazione:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now scraperflight.service scraperflight-daily.timer
```

## Accesso da altri dispositivi (facoltativo)

Per pubblicare il sito usa un reverse proxy con HTTPS, necessario per le notifiche push fuori da `localhost`. Il proxy deve inoltrare a `http://127.0.0.1:8765` mantenendo l'intestazione `Host`. Esempio per Apache (moduli `proxy` e `proxy_http`), a cui aggiungere il certificato:

```apache
<VirtualHost *:80>
    ServerName voli.example.com
    ProxyPreserveHost On
    ProxyPass / http://127.0.0.1:8765/
    ProxyPassReverse / http://127.0.0.1:8765/
</VirtualHost>
```

Poi aggiungi nella sezione `[Service]` di `scraperflight.service`:

```ini
Environment=ALLOWED_HOSTS=voli.example.com
Environment=COOKIE_SECURE=1
```

## File da non pubblicare

`config.json`, i database, i log, i report e la chiave `vapid_private.pem` (creata automaticamente per le notifiche) sono già esclusi tramite `.gitignore`. Conserva una copia della chiave: se cambia, i dispositivi devono iscriversi di nuovo alle notifiche.

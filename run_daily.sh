#!/bin/sh
cd "$(dirname "$0")"
# il report va rigenerato anche se una delle ricerche è fallita
.venv/bin/python scraper.py >> scraper.log 2>&1
.venv/bin/python report.py >> scraper.log 2>&1
.venv/bin/python push.py >> scraper.log 2>&1  # avvisi di prezzo ai dispositivi iscritti

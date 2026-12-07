#!/usr/bin/env python3
"""Snapshot giornaliero del punteggio con le STESSE regole della pagina: apre la pagina pubblicata in Chromium headless
(regole predefinite, localStorage vuoto), aspetta che il punteggio sia calcolato e legge il record da window.FX_V3.jobRecord().
Scrive data/score-history.json (schema fxdesk.score-history/1). Se la pagina non risponde, non scrive nulla (lo storico resta)."""
import json, os, sys, datetime as dt
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.path.join(ROOT, "data", "score-history.json")
PAGE = os.environ.get("FXDESK_URL", "https://fx-macro-desk-6f0f09ed.deed.page/") + "?job=1#quadro"
NOW = dt.datetime.now(dt.timezone.utc)

def n_ok(r):
    return sum(1 for b in (r.get("pairs") or {}).values() for blk in (b.get("macro"), b.get("market")) if blk for f in blk.get("factors", []) if f.get("dir") is not None and (f.get("w") or 0) > 0)

def main():
    d_ny = NOW.astimezone(ZoneInfo("America/New_York")).date()
    if d_ny.weekday() >= 5: print("weekend: nessuno snapshot"); return
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1280, "height": 900})
        errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(PAGE, wait_until="domcontentloaded", timeout=90000)
        pg.wait_for_function("document.body.dataset.v3Loaded === '1' && window.FX_V3 && typeof window.FX_V3.jobRecord === 'function'", timeout=300000)
        rec = pg.evaluate("window.FX_V3.jobRecord()"); b.close()
    if not rec or not rec.get("pairs"): print("record vuoto"); sys.exit(1)
    rec["date"] = d_ny.isoformat(); rec["source"] = "github-actions"; rec["page"] = PAGE; rec["page_errors"] = errs[:5]
    try: H = json.load(open(OUT))
    except Exception: H = {"schema": "fxdesk.score-history/1", "days": []}
    days = {r["date"]: r for r in H.get("days", [])}
    old = days.get(rec["date"])
    if old and n_ok(old) > n_ok(rec): print("tengo lo snapshot più completo già salvato"); return
    days[rec["date"]] = rec
    H = {"schema": "fxdesk.score-history/1", "updated": NOW.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
         "note": "Un record per seduta (data di New York), calcolato dalla pagina pubblicata con le regole predefinite (RULE_DEFAULT, rules fxdesk:rules:v5).",
         "days": sorted(days.values(), key=lambda r: r["date"])}
    json.dump(H, open(OUT, "w"), ensure_ascii=False, indent=1)
    print("snapshot salvato", rec["date"], "fattori disponibili:", n_ok(rec))

if __name__ == "__main__": main()

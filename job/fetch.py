#!/usr/bin/env python3
"""FX Macro Desk — job server-side (GitHub Actions). Solo libreria standard.
Modalità:
  intraday : quotazioni CNBC (proxy) per rendimenti/Gilt/future Fed -> data/intraday.json, data/daily-closes.json, data/fed-path.json;
             controllo nuovi comunicati Fed/BCE/BoE; fonti ufficiali lente solo se market.json ha più di SLOW_MAX_H ore.
  full     : tutto (ufficiali BoE/BCE/FRED, CFTC, comunicati, intraday). Lo snapshot del punteggio lo fa job/score_snapshot.py.
Ogni fonte è isolata: se fallisce si registra stato/errore e si conserva l'ultimo valore buono con la sua data. Nessun numero inventato."""
import csv, io, json, os, re, sys, time, html, zipfile, datetime as dt, urllib.request, urllib.error, urllib.parse, urllib.parse
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(__file__))
import xlsx

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA = os.path.join(ROOT, "data")
BOT_UA = "fx-macro-desk-data/1.0 (+https://github.com/Sampome22/fx-macro-desk-data)"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
NOW = dt.datetime.now(dt.timezone.utc)
NOW_ISO = NOW.replace(microsecond=0).isoformat().replace("+00:00", "Z")
NY = ZoneInfo("America/New_York")
SLOW_MAX_H = 6
INTRADAY_DAYS = 10

def log(*a): print("[job]", *a, flush=True)

def get(url, headers=None, timeout=60, tries=3, binary=False, ua=None):
    h = {"User-Agent": ua or UA, "Accept": "*/*", "Accept-Language": "en-GB,en;q=0.9"}
    h.update(headers or {})
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                b = r.read()
                return b if binary else b.decode("utf-8", "replace")
        except Exception as e:
            last = e; time.sleep(3 * (i + 1))
    raise RuntimeError(f"{type(last).__name__}: {last}")

def load(name, default):
    p = os.path.join(DATA, name)
    try:
        with open(p) as f: return json.load(f)
    except Exception: return default

def dump(name, obj, compact_series=False):
    """Scrive solo se il contenuto (esclusi i campi 'updated') è cambiato. Ritorna True se scritto."""
    p = os.path.join(DATA, name)
    old = load(name, None)
    strip = lambda o: json.dumps({k: v for k, v in o.items() if k != "updated"}, sort_keys=True) if isinstance(o, dict) else json.dumps(o)
    if old is not None and strip(old) == strip(obj):
        return False
    obj["updated"] = NOW_ISO
    os.makedirs(DATA, exist_ok=True)
    with open(p, "w") as f:
        if compact_series:  # una riga per serie: diff git piccoli
            f.write("{\n")
            items = list(obj.items())
            for i, (k, v) in enumerate(items):
                if isinstance(v, dict) and v and all(isinstance(x, (dict, list)) for x in v.values()):
                    f.write(f' {json.dumps(k)}: {{\n')
                    sub = list(v.items())
                    for j, (sk, sv) in enumerate(sub):
                        f.write(f'  {json.dumps(sk)}: {json.dumps(sv, separators=(",", ":"), ensure_ascii=False)}{"," if j < len(sub) - 1 else ""}\n')
                    f.write(f' }}{"," if i < len(items) - 1 else ""}\n')
                else:
                    f.write(f' {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}{"," if i < len(items) - 1 else ""}\n')
            f.write("}\n")
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    return True

def merge_pts(old, new, since=None):
    m = {o["p"]: o["v"] for o in (old or [])}
    for o in new: m[o["p"]] = o["v"]
    pts = [{"p": p, "v": v} for p, v in sorted(m.items()) if v is not None]
    return [o for o in pts if not since or o["p"] >= since]

def days_ago(n): return (NOW.date() - dt.timedelta(days=n)).isoformat()

# ------------------------------------------------------------------ fonti ufficiali lente -> market.json
SERIES_META = {
    # BoE
    "gilt_10y": dict(label="Gilt UK 10 anni (nominal par yield)", source="Bank of England, IADB IUDMNPY", url="https://www.bankofengland.co.uk/boeapps/database/", kind="off", unit="%", freq="giornaliera", note="Rendimento par a 10 anni dalla curva stimata BoE; pubblicato il giorno lavorativo successivo."),
    "gilt_5y": dict(label="Gilt UK 5 anni (nominal par yield)", source="Bank of England, IADB IUDSNPY", url="https://www.bankofengland.co.uk/boeapps/database/", kind="off", unit="%", freq="giornaliera", note=""),
    "gilt_2y": dict(label="Gilt UK 2 anni (spot zero coupon, curva BoE)", source="Bank of England, yield curves (GLC nominal, spot 2 anni)", url="https://www.bankofengland.co.uk/statistics/yield-curves", kind="off", unit="%", freq="giornaliera", note="Nella banca dati IADB non esiste un 2 anni: si usa il punto a 2 anni della curva spot stimata dalla BoE (zero coupon, composizione continua). Non è identico al rendimento par/CMT del Treasury: differenza tipicamente di pochi pb."),
    "sonia": dict(label="SONIA", source="Bank of England, IADB IUDSOIA", url="https://www.bankofengland.co.uk/markets/sonia-benchmark", kind="off", unit="%", freq="giornaliera", note=""),
    "bank_rate": dict(label="Bank Rate", source="Bank of England, IADB IUDBEDR", url="https://www.bankofengland.co.uk/monetary-policy/the-interest-rate-bank-rate", kind="off", unit="%", freq="giornaliera", note=""),
    "boe_ois_fwd_3m": dict(label="OIS SONIA forward istantaneo 3 mesi", source="Bank of England, OIS curve (short end)", url="https://www.bankofengland.co.uk/statistics/yield-curves", kind="off", unit="%", freq="giornaliera", note="Curva OIS stimata dalla BoE; forward istantaneo tra 3 mesi."),
    "boe_ois_fwd_6m": dict(label="OIS SONIA forward istantaneo 6 mesi", source="Bank of England, OIS curve (short end)", url="https://www.bankofengland.co.uk/statistics/yield-curves", kind="off", unit="%", freq="giornaliera", note=""),
    "boe_ois_fwd_9m": dict(label="OIS SONIA forward istantaneo 9 mesi", source="Bank of England, OIS curve (short end)", url="https://www.bankofengland.co.uk/statistics/yield-curves", kind="off", unit="%", freq="giornaliera", note=""),
    "boe_ois_fwd_12m": dict(label="OIS SONIA forward istantaneo 12 mesi", source="Bank of England, OIS curve (short end)", url="https://www.bankofengland.co.uk/statistics/yield-curves", kind="off", unit="%", freq="giornaliera", note=""),
    # BCE
    "estr": dict(label="€STR", source="BCE Data Portal EST/B.EU000A2X2A25.WT", url="https://data.ecb.europa.eu/data/datasets/EST", kind="off", unit="%", freq="giornaliera", note=""),
    "ecb_dfr": dict(label="BCE tasso sui depositi", source="BCE Data Portal FM/D.U2.EUR.4F.KR.DFR.LEV", url="https://data.ecb.europa.eu/", kind="off", unit="%", freq="giornaliera", note=""),
    "ecb_fwd_3m": dict(label="BCE curva AAA, forward istantaneo 3 mesi", source="BCE Data Portal YC IF_3M", url="https://data.ecb.europa.eu/data/datasets/YC", kind="off", unit="%", freq="giornaliera", note="Curva dei titoli di Stato AAA dell'area euro, NON una curva OIS €STR: include premio a termine e spread sovrano."),
    "ecb_fwd_6m": dict(label="BCE curva AAA, forward istantaneo 6 mesi", source="BCE Data Portal YC IF_6M", url="https://data.ecb.europa.eu/data/datasets/YC", kind="off", unit="%", freq="giornaliera", note=""),
    "ecb_fwd_9m": dict(label="BCE curva AAA, forward istantaneo 9 mesi", source="BCE Data Portal YC IF_9M", url="https://data.ecb.europa.eu/data/datasets/YC", kind="off", unit="%", freq="giornaliera", note=""),
    "ecb_fwd_12m": dict(label="BCE curva AAA, forward istantaneo 1 anno", source="BCE Data Portal YC IF_1Y", url="https://data.ecb.europa.eu/data/datasets/YC", kind="off", unit="%", freq="giornaliera", note=""),
    # FRED
    "us_tips10": dict(label="USA TIPS 10 anni (rendimento reale)", source="FRED DFII10 (Board of Governors, H.15)", url="https://fred.stlouisfed.org/series/DFII10", kind="off", unit="%", freq="giornaliera", note="Pubblicato con un giorno di ritardo."),
    "us_tips5": dict(label="USA TIPS 5 anni", source="FRED DFII5", url="https://fred.stlouisfed.org/series/DFII5", kind="off", unit="%", freq="giornaliera", note=""),
    "us_bei10": dict(label="USA breakeven 10 anni", source="FRED T10YIE", url="https://fred.stlouisfed.org/series/T10YIE", kind="off", unit="%", freq="giornaliera", note="Nominale 10a − TIPS 10a (calcolo Fed St. Louis su dati ufficiali)."),
    "us_bei5": dict(label="USA breakeven 5 anni", source="FRED T5YIE", url="https://fred.stlouisfed.org/series/T5YIE", kind="off", unit="%", freq="giornaliera", note=""),
    "vix": dict(label="VIX (chiusura)", source="FRED VIXCLS (Cboe)", url="https://fred.stlouisfed.org/series/VIXCLS", kind="off", unit="punti", freq="giornaliera", note="Chiusura ufficiale Cboe; su FRED arriva il giorno dopo."),
    "brent": dict(label="Brent spot (Europa)", source="FRED DCOILBRENTEU (EIA)", url="https://fred.stlouisfed.org/series/DCOILBRENTEU", kind="off", unit="$/barile", freq="giornaliera", note="Prezzo spot EIA, con ritardo di alcuni giorni; diverso dal future di 1a scadenza."),
    "wti": dict(label="WTI spot (Cushing)", source="FRED DCOILWTICO (EIA)", url="https://fred.stlouisfed.org/series/DCOILWTICO", kind="off", unit="$/barile", freq="giornaliera", note="Spot EIA, con ritardo di alcuni giorni."),
    "henry_hub": dict(label="Gas USA Henry Hub spot", source="FRED DHHNGSP (EIA)", url="https://fred.stlouisfed.org/series/DHHNGSP", kind="off", unit="$/MMBtu", freq="giornaliera", note="Gas USA: NON è un sostituto del TTF europeo."),
    "gas_eu_monthly": dict(label="Gas naturale UE (media mensile, base TTF)", source="FRED PNGASEUUSDM (FMI, Primary Commodity Prices)", url="https://fred.stlouisfed.org/series/PNGASEUUSDM", kind="off", unit="$/MMBtu", freq="mensile", note="Media mensile FMI del gas europeo (riferimento TTF Paesi Bassi). Il TTF giornaliero non ha fonti gratuite accessibili."),
}

def iadb(code, start):
    d = dt.date.fromisoformat(start).strftime("%d/%b/%Y")
    url = f"https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom={d}&Dateto=now&SeriesCodes={code}&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N"
    t = get(url)
    pts = []
    for row in csv.reader(io.StringIO(t)):
        if len(row) < 2: continue
        try:
            p = dt.datetime.strptime(row[0].strip(), "%d %b %Y").date().isoformat(); v = float(row[1])
        except ValueError: continue
        pts.append({"p": p, "v": v})
    if not pts: raise RuntimeError(f"IADB {code}: nessuna osservazione (risposta: {t[:120]!r})")
    return pts

def fred(sid, start):
    t = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}", ua=BOT_UA, timeout=45)  # FRED blocca gli UA da browser dei client non-browser
    pts = []
    for row in list(csv.reader(io.StringIO(t)))[1:]:
        try: pts.append({"p": row[0], "v": float(row[1])})
        except (ValueError, IndexError): pass  # "." = nessun dato quel giorno
    if not pts: raise RuntimeError(f"FRED {sid}: nessuna osservazione (risposta: {t[:120]!r})")
    return pts

def ecb(key, start):
    t = get(f"https://data-api.ecb.europa.eu/service/data/{key}?startPeriod={start}&format=csvdata")
    rd = csv.DictReader(io.StringIO(t)); pts = []
    for r in rd:
        try: pts.append({"p": r["TIME_PERIOD"], "v": float(r["OBS_VALUE"])})
        except (ValueError, KeyError, TypeError): pass
    if not pts: raise RuntimeError(f"BCE {key}: nessuna osservazione")
    return pts

def boe_curve_points(xbytes, sheet, header_label, targets):
    """Dal file xlsx BoE: per ogni riga-data, valori alle scadenze target (mesi o anni). Ritorna {target: [pts]}."""
    rows = xlsx.read_sheet(xbytes, sheet)
    hdr = next(r for r in rows if r and r[0] == header_label)
    cols = {}
    for t in targets:
        best = min((i for i in range(1, len(hdr)) if isinstance(hdr[i], float)), key=lambda i: abs(hdr[i] - t))
        if abs(hdr[best] - t) > 0.01: raise RuntimeError(f"scadenza {t} non trovata in {sheet}")
        cols[t] = best
    out = {t: [] for t in targets}
    for r in rows:
        if not r or not isinstance(r[0], float) or r[0] < 30000: continue
        p = xlsx.xl_date(r[0])
        for t, c in cols.items():
            v = r[c] if c < len(r) else None
            if isinstance(v, float): out[t].append({"p": p, "v": round(v, 5)})
    return out

def boe_curves(M):
    """Gilt 2a (curva GLC) e forward OIS 3/6/9/12m. File del mese corrente ogni volta; archivi grandi solo se serve."""
    base = "https://www.bankofengland.co.uk/-/media/boe/files/statistics/yield-curves/"
    need_arch = len((M.get("gilt_2y") or {}).get("pts", [])) < 400 or len((M.get("boe_ois_fwd_12m") or {}).get("pts", [])) < 200 or NOW.day <= 3
    files = []
    z = zipfile.ZipFile(io.BytesIO(get(base + "latest-yield-curve-data.zip", binary=True, timeout=120)))
    files += [("glc", z.read(n)) for n in z.namelist() if n.startswith("GLC Nominal daily")]
    files += [("ois", z.read(n)) for n in z.namelist() if n.startswith("OIS daily")]
    if need_arch:
        log("BoE: scarico gli archivi delle curve (storico)")
        za = zipfile.ZipFile(io.BytesIO(get(base + "oisddata.zip", binary=True, timeout=300)))
        files += [("ois", za.read(n)) for n in za.namelist() if "2025 to present" in n]
        zg = zipfile.ZipFile(io.BytesIO(get(base + "glcnominalddata.zip", binary=True, timeout=300)))
        files += [("glc", zg.read(n)) for n in zg.namelist() if "2025 to present" in n or "2016 to 2024" in n]
    res = {"gilt_2y": [], "boe_ois_fwd_3m": [], "boe_ois_fwd_6m": [], "boe_ois_fwd_9m": [], "boe_ois_fwd_12m": []}
    for kind, b in files:
        if kind == "glc":
            o = boe_curve_points(b, "4. spot curve", "years:", [2.0])
            res["gilt_2y"] += [x for x in o[2.0] if x["p"] >= days_ago(3 * 365 + 40)]
        else:
            o = boe_curve_points(b, "1. fwds, short end", "months:", [3, 6, 9, 12])
            for m in (3, 6, 9, 12): res[f"boe_ois_fwd_{m}m"] += [x for x in o[m] if x["p"] >= days_ago(500)]
    return res

def set_series(M, key, fn, since):
    meta = SERIES_META[key]; old = M.get(key) or {}
    t0 = time.time()
    try:
        pts = fn()
        pts = merge_pts(old.get("pts"), pts, since)
        M[key] = dict(meta, status="ok", error=None, fetched=NOW_ISO, last=pts[-1], pts=pts)
        log("ok", key, pts[-1], f"{time.time()-t0:.1f}s")
    except Exception as e:
        log("ERRORE", key, e)
        M[key] = dict(meta, status="error", error=str(e)[:300], fetched=old.get("fetched"), last=old.get("last"), pts=old.get("pts", []), failed_at=NOW_ISO)

def run_market():
    M = (load("market.json", {}) or {}).get("series", {})
    s3, s1 = days_ago(3 * 365 + 40), days_ago(500)
    for key, code, since in [("gilt_10y", "IUDMNPY", s3), ("gilt_5y", "IUDSNPY", s1), ("sonia", "IUDSOIA", s1), ("bank_rate", "IUDBEDR", s1)]:
        set_series(M, key, lambda c=code, s=since: iadb(c, s), since)
    try:
        cv = boe_curves(M)
        for k, pts in cv.items():
            if not pts: raise RuntimeError("curva BoE vuota per " + k)
        for k, pts in cv.items(): set_series(M, k, lambda p=pts: p, s3 if k == "gilt_2y" else s1)
    except Exception as e:
        for k in ["gilt_2y", "boe_ois_fwd_3m", "boe_ois_fwd_6m", "boe_ois_fwd_9m", "boe_ois_fwd_12m"]:
            set_series(M, k, lambda e=e: (_ for _ in ()).throw(RuntimeError(f"curve BoE: {e}")), s1)
    for key, k in [("estr", "EST/B.EU000A2X2A25.WT"), ("ecb_dfr", "FM/D.U2.EUR.4F.KR.DFR.LEV"), ("ecb_fwd_3m", "YC/B.U2.EUR.4F.G_N_A.SV_C_YM.IF_3M"), ("ecb_fwd_6m", "YC/B.U2.EUR.4F.G_N_A.SV_C_YM.IF_6M"), ("ecb_fwd_9m", "YC/B.U2.EUR.4F.G_N_A.SV_C_YM.IF_9M"), ("ecb_fwd_12m", "YC/B.U2.EUR.4F.G_N_A.SV_C_YM.IF_1Y")]:
        set_series(M, key, lambda k=k: ecb(k, s1), s1)
    for key, sid in [("us_tips10", "DFII10"), ("us_tips5", "DFII5"), ("us_bei10", "T10YIE"), ("us_bei5", "T5YIE"), ("vix", "VIXCLS"), ("brent", "DCOILBRENTEU"), ("wti", "DCOILWTICO"), ("henry_hub", "DHHNGSP")]:
        set_series(M, key, lambda s=sid: fred(s, s1), s1)
    set_series(M, "gas_eu_monthly", lambda: fred("PNGASEUUSDM", "2015-01-01"), "2015-01-01")
    out = {"schema": "fxdesk.market/1", "updated": NOW_ISO,
           "unavailable": {"ttf_daily": "TTF giornaliero: nessuna fonte gratuita accessibile da server (ICE Endex a pagamento). Disponibile solo la media mensile FMI (gas_eu_monthly).",
                           "estr_ois_curve": "Curva OIS €STR: la BCE non la pubblica; disponibili solo €STR e la curva AAA dei titoli di Stato (forward ecb_fwd_*).",
                           "uk_linkers_real": "Rendimenti reali UK: presenti nei file BoE (GLC real) ma non integrati; vedi README."},
           "series": M}
    return out

# ------------------------------------------------------------------ BCE: copia delle serie lette dalla pagina (il Data Portal a volte risponde al browser senza CORS)
ECB_KEYS = {"FM/D.U2.EUR.4F.KR.DFR.LEV": "2023-01-01", "EST/B.EU000A2X2A25.WT": "2025-05-01", "EXR/D.USD.EUR.SP00.A": "2022-08-01", "EXR/D.GBP.EUR.SP00.A": "2022-08-01"}
ECB_KEYS.update({f"YC/B.U2.EUR.4F.G_N_A.SV_C_YM.{k}": "2025-05-01" for k in ["SR_3M", "SR_6M", "SR_1Y", "SR_2Y", "IF_3M", "IF_6M", "IF_9M", "IF_1Y"]})
def run_ecb(only=None):
    old = (load("ecb.json", {}) or {}).get("series", {}); out = dict(old)
    for key, since in ECB_KEYS.items():
        if only and not key.startswith(only): continue
        st = since if isinstance(since, str) else days_ago(since); o = old.get(key) or {}
        try:
            pts = merge_pts(o.get("pts"), ecb(key, st), st)
            out[key] = {"status": "ok", "error": None, "fetched": NOW_ISO, "last": pts[-1], "pts": pts}
        except Exception as e:
            log("ERRORE BCE", key, e)
            out[key] = {"status": "error", "error": str(e)[:300], "fetched": o.get("fetched"), "last": o.get("last"), "pts": o.get("pts", []), "failed_at": NOW_ISO}
    return {"schema": "fxdesk.ecb/1", "updated": NOW_ISO, "source": "BCE Data Portal (data-api.ecb.europa.eu), serie identiche a quelle lette dalla pagina", "kind": "off", "series": out}

# ------------------------------------------------------------------ CFTC legacy + TFF
CFTC = {"eur": "099741", "gbp": "096742", "jpy": "097741", "chf": "092741", "cad": "090741", "aud": "232741", "nzd": "112741"}
def run_cftc():
    old = load("cftc.json", {"markets": {}}); out = {"schema": "fxdesk.cftc/1", "updated": NOW_ISO, "source": "CFTC Commitments of Traders, Public Reporting (Socrata): legacy futures-only 6dca-aqww, TFF futures-only gpe5-46if", "url": "https://publicreporting.cftc.gov/", "kind": "off", "markets": {}, "status": {}}
    since = days_ago(int(5.3 * 365))
    codes = ",".join(f"'{c}'" for c in CFTC.values())
    def q(ds, sel):
        u = f"https://publicreporting.cftc.gov/resource/{ds}.json?$select={sel}&$where=cftc_contract_market_code%20in({codes})%20AND%20report_date_as_yyyy_mm_dd%3E='{since}'&$order=report_date_as_yyyy_mm_dd&$limit=5000"
        return json.loads(get(u.replace(" ", "%20")))
    n = lambda x: int(float(x)) if x not in (None, "") else None
    for ds, name, sel, fn in [
        ("6dca-aqww", "legacy", "report_date_as_yyyy_mm_dd,cftc_contract_market_code,noncomm_positions_long_all,noncomm_positions_short_all,open_interest_all",
         lambda r: {"p": r["report_date_as_yyyy_mm_dd"][:10], "nc_long": n(r.get("noncomm_positions_long_all")), "nc_short": n(r.get("noncomm_positions_short_all")), "oi": n(r.get("open_interest_all"))}),
        ("gpe5-46if", "tff", "report_date_as_yyyy_mm_dd,cftc_contract_market_code,open_interest_all,dealer_positions_long_all,dealer_positions_short_all,asset_mgr_positions_long,asset_mgr_positions_short,lev_money_positions_long,lev_money_positions_short,other_rept_positions_long,other_rept_positions_short",
         lambda r: {"p": r["report_date_as_yyyy_mm_dd"][:10], "oi": n(r.get("open_interest_all")), "dealer_long": n(r.get("dealer_positions_long_all")), "dealer_short": n(r.get("dealer_positions_short_all")), "am_long": n(r.get("asset_mgr_positions_long")), "am_short": n(r.get("asset_mgr_positions_short")), "lm_long": n(r.get("lev_money_positions_long")), "lm_short": n(r.get("lev_money_positions_short")), "other_long": n(r.get("other_rept_positions_long")), "other_short": n(r.get("other_rept_positions_short"))})]:
        try:
            rows = q(ds, sel)
            for k, c in CFTC.items():
                out["markets"].setdefault(k, {})[name] = [fn(r) for r in rows if r.get("cftc_contract_market_code") == c]
                if not out["markets"][k][name]: raise RuntimeError(f"nessuna riga per {k}")
            out["status"][name] = {"status": "ok", "last": max(x["p"] for k in CFTC for x in out["markets"][k][name])}
        except Exception as e:
            log("ERRORE CFTC", name, e)
            for k in CFTC: out["markets"].setdefault(k, {})[name] = ((old.get("markets") or {}).get(k) or {}).get(name, [])
            out["status"][name] = {"status": "error", "error": str(e)[:300], "failed_at": NOW_ISO}
    return out

# ------------------------------------------------------------------ comunicati Fed / BCE / BoE
def paras(t, start_pat, stop_pats, min_len=40):
    i = t.find(start_pat)
    if i < 0: raise RuntimeError(f"ancora non trovata: {start_pat}")
    out = []
    for m in re.finditer(r"<(p|h2|h3)[^>]*>(.*?)</\1>", t[i:], re.S):
        s = html.unescape(re.sub(r"<[^>]+>", " ", m.group(2))); s = re.sub(r"\s+", " ", s).strip()
        if any(s.startswith(x) for x in stop_pats): break
        if m.group(1) == "p" and len(s) >= min_len and s != "***": out.append(s)
    if not out: raise RuntimeError("testo vuoto")
    return out

def fed_list():
    t = get("https://www.federalreserve.gov/feeds/press_monetary.xml")
    items = re.findall(r"<item>.*?<title>(.*?)</title>.*?<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", t, re.S)
    out = []
    for title, link in items:
        if "FOMC statement" in title and "Implementation" not in title:
            m = re.search(r"monetary(\d{8})a\.htm", link)
            if m: out.append({"date": f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:]}", "title": html.unescape(title), "url": link.strip()})
    return sorted(out, key=lambda x: x["date"], reverse=True)

def fed_text(url):
    t = get(url)
    ps = paras(t, 'id="article"', ["For media inquiries", "Implementation Note"])
    ps = [p.split("-->")[-1].strip() for p in ps]
    return [p for p in ps if not p.startswith("For release at")]

def ecb_list():
    out = []
    for y in (NOW.year, NOW.year - 1):
        try: t = get(f"https://www.ecb.europa.eu/press/govcdec/mopo/{y}/html/index_include.en.html")
        except Exception: continue
        for u in re.findall(r'href="(/press/pr/date/\d{4}/html/ecb\.mp(\d{6})~[0-9a-f]+\.en\.html)"', t):
            d = "20" + u[1][:2] + "-" + u[1][2:4] + "-" + u[1][4:]
            if not any(o["url"].endswith(u[0]) for o in out): out.append({"date": d, "title": "Monetary policy decisions", "url": "https://www.ecb.europa.eu" + u[0]})
        if len(out) >= 2: break
    return sorted(out, key=lambda x: x["date"], reverse=True)

def ecb_text(url):
    return paras(get(url), "<main", ["The President of the ECB will comment", "Related topics", "European Central Bank"])

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"]
def boe_list(known):
    """Le pagine BoE hanno URL /monetary-policy-summary-and-minutes/AAAA/mese-AAAA. Si provano i mesi recenti (dal più nuovo)."""
    out = []; y, m = NOW.year, NOW.month
    for _ in range(9):
        url = f"https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/{y}/{MONTHS[m-1]}-{y}"
        if url in known: out.append(known[url])
        else:
            try:
                t = get(url, tries=1, timeout=30)
                if "Monetary Policy Summary," in t and "meeting ending on" in t:
                    dm = re.search(r"meeting ending on (\d{1,2} \w+ \d{4})", t)
                    d = dt.datetime.strptime(dm.group(1), "%d %B %Y").date().isoformat() if dm else f"{y}-{m:02d}-01"
                    tm = re.search(r"<title>(.*?)</title>", t, re.S)
                    out.append({"date": d, "title": html.unescape(tm.group(1).split("|")[0].strip()) if tm else "Monetary Policy Summary", "url": url, "_html": t})
            except Exception: pass
        if len(out) >= 2: break
        m -= 1
        if m == 0: m, y = 12, y - 1
    return out

def boe_text(t):
    return paras(t, "Monetary Policy Summary,", ["Minutes of the Monetary Policy Committee"])

def run_statements():
    old = load("statements.json", {"banks": {}}); banks = {}; status = {}
    for k in ("fed", "ecb", "boe"):
        ob = (old.get("banks") or {}).get(k) or {}
        known = {x["url"]: x for x in (ob.get("latest"), ob.get("previous")) if x and x.get("text")}
        try:
            lst = fed_list() if k == "fed" else ecb_list() if k == "ecb" else boe_list(known)
            if len(lst) < 2: raise RuntimeError("trovati meno di 2 comunicati")
            pair = []
            for it in lst[:2]:
                if it["url"] in known: pair.append(known[it["url"]]); continue
                ps = fed_text(it["url"]) if k == "fed" else ecb_text(it["url"]) if k == "ecb" else boe_text(it.get("_html") or get(it["url"]))
                pair.append({"date": it["date"], "title": it["title"], "url": it["url"], "fetched": NOW_ISO, "text": "\n\n".join(ps), "note": None})
            banks[k] = {"latest": pair[0], "previous": pair[1]}
            status[k] = {"status": "ok", "latest": pair[0]["date"]}
        except Exception as e:
            log("ERRORE comunicati", k, e)
            banks[k] = ob; status[k] = {"status": "error", "error": str(e)[:300], "failed_at": NOW_ISO}
    return {"schema": "fxdesk.statements/1", "updated": NOW_ISO, "banks": banks, "status": status}

# ------------------------------------------------------------------ CNBC intraday (proxy) + percorso Fed
CNBC_SYMS = ["US2Y", "US10Y", "DE2Y-DE", "DE10Y-DE", "UK2Y-GB", "UK10Y-GB", "GB1Y-GB", "US10YTIP", "IT10Y-IT", "FR10Y-FR", "EUR=", "GBP=", ".VIX", ".MOVE", "@LCO.1",
             "JP2Y-JP", "JP10Y-JP", "CH2Y-CH", "CH10Y-CH", "CA2Y-CA", "CA10Y-CA", "AU2Y-AU", "AU10Y-AU", "NZ2Y-NZ", "NZ10Y-NZ",
             "JPY=", "CHF=", "CAD=", "AUD=", "NZD=", "@CL.1", "@HG.1"] + [f"@FF.{i}" for i in range(1, 14)]
MESI = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
def cnbc_quotes():
    url = "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols=" + urllib.parse.quote("|".join(CNBC_SYMS)) + "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json&events=1"
    d = json.loads(get(url, headers={"Origin": "https://www.cnbc.com", "Referer": "https://www.cnbc.com/", "Accept": "application/json, text/plain, */*"}))
    out = {}
    for q in d["FormattedQuoteResult"]["FormattedQuote"]:
        if str(q.get("code")) != "0" or q.get("last") in (None, ""): continue
        try: v = float(str(q["last"]).replace("%", "").replace(",", ""))
        except ValueError: continue
        try: t = dt.datetime.strptime(q["last_time"], "%Y-%m-%dT%H:%M:%S.%f%z").astimezone(dt.timezone.utc)
        except Exception: continue
        # CNBC a volte restituisce per i future un last_time con data sbagliata (anche nel futuro, es. 15/12 23:46 visto il 15/12 alle 00:27 UTC):
        # un orario nel futuro non è una quotazione reale, si usa l'ora del job.
        if t > NOW + dt.timedelta(minutes=5): t = NOW
        out[q["symbol"]] = {"v": v, "t": t.replace(microsecond=0).isoformat().replace("+00:00", "Z"), "name": q.get("name", "")}
    if not out: raise RuntimeError("CNBC: nessuna quotazione")
    return out

def fed_R(q):
    R = {}
    for i in range(1, 14):
        x = q.get(f"@FF.{i}")
        if not x: continue
        m = re.search(r"\((\w{3})'(\d{2})\)", x["name"] or "")
        if m: R[f"20{m.group(2)}-{MESI[m.group(1)]:02d}"] = round(100 - x["v"], 4)
    return R

def ym_add(ym, n):
    y, m = map(int, ym.split("-")); m += n
    while m > 12: m -= 12; y += 1
    return f"{y}-{m:02d}"

def _iso(t): return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")

def _later_by(a, b, hours):
    try: return dt.datetime.fromisoformat(a.replace("Z", "+00:00")) - dt.datetime.fromisoformat(b.replace("Z", "+00:00")) > dt.timedelta(hours=hours)
    except Exception: return False

def sanitize_times(I, C, FP):
    """Pulisce orari impossibili già salvati (v6.2): quotazioni nel futuro o fuori ordine, chiusure con data diversa da quella dell'orario,
    chiusure dei future Fed nei fine settimana, ts delle istantanee Fed che non cadono nella seduta indicata. Restituisce anche il numero di correzioni."""
    lim = _iso(NOW + dt.timedelta(minutes=5)); n = 0
    def ny_date(ts):
        try: return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(NY).date().isoformat()
        except Exception: return None
    def monotonic(arr, key):
        # scarta i punti il cui orario supera di oltre 6 ore quello di un punto salvato dopo (segno di orario errato)
        out, mn = [], None
        for a in reversed(arr):
            k = key(a)
            if k > lim or (mn is not None and _later_by(k, mn, 6)): continue
            out.append(a); mn = k if mn is None else min(mn, k)
        return list(reversed(out))
    for s, arr in list((I.get("quotes") or {}).items()):
        new = monotonic(arr, lambda a: a[0])
        if len(new) != len(arr): n += len(arr) - len(new); I["quotes"][s] = new
    for s, arr in list((C.get("closes") or {}).items()):
        new = [c for c in arr if len(c) < 3 or (c[2] <= lim and ny_date(c[2]) == c[0])]
        if s.startswith("@FF."): new = [c for c in new if dt.date.fromisoformat(c[0]).weekday() < 5]
        if len(new) != len(arr): n += len(arr) - len(new); C["closes"][s] = new
    for k, x in (FP.get("days") or {}).items():
        ts = x.get("ts")
        if isinstance(ts, str) and (ts > lim or ny_date(ts) != k):
            x["ts_non_valido"] = ts; x["ts"] = None; n += 1
    if FP.get("intraday"):
        new = monotonic([x for x in FP["intraday"] if isinstance(x.get("ts"), str)], lambda x: x["ts"])
        if len(new) != len(FP["intraday"]): n += len(FP["intraday"]) - len(new); FP["intraday"] = new
    return I, C, FP, n

def run_intraday():
    import urllib.parse  # noqa
    I = load("intraday.json", {"quotes": {}}); C = load("daily-closes.json", {"closes": {}}); FP = load("fed-path.json", {"days": {}, "intraday": []})
    I, C, FP, _fixed = sanitize_times(I, C, FP)
    if _fixed: log("orari corretti/scartati:", _fixed)
    st = {}
    try:
        q = cnbc_quotes()
        cut = (NOW - dt.timedelta(days=INTRADAY_DAYS)).isoformat().replace("+00:00", "Z")
        quotes = I.get("quotes", {}); closes = C.get("closes", {})
        for s, x in q.items():
            arr = [a for a in quotes.get(s, []) if a[0] >= cut]
            if not arr or arr[-1][0] != x["t"]: arr.append([x["t"], x["v"]])
            quotes[s] = arr
            # chiusura giornaliera = ultima quotazione della seduta (data di New York)
            d = dt.datetime.fromisoformat(x["t"].replace("Z", "+00:00")).astimezone(NY).date().isoformat()
            ca = [c for c in closes.get(s, []) if c[0] != d] + [[d, x["v"], x["t"]]]
            closes[s] = sorted(ca)
        I = {"schema": "fxdesk.intraday/1", "updated": NOW_ISO, "source": "CNBC quote feed (proxy di mercato, ritardato, non ufficiale)", "kind": "proxy", "keep_days": INTRADAY_DAYS, "format": "[ora UTC dell'ultima quotazione, valore]", "quotes": quotes}
        C = {"schema": "fxdesk.daily-closes/1", "updated": NOW_ISO, "source": "CNBC quote feed (proxy): ultima quotazione vista dal job per seduta (data di New York)", "kind": "proxy", "format": "[data NY, valore, ora UTC quotazione]", "closes": closes}
        st["cnbc"] = {"status": "ok", "n": len(q), "last_quote": max(x["t"] for x in q.values()), "missing": sorted(set(CNBC_SYMS) - set(q))}
    except Exception as e:
        log("ERRORE CNBC", e); st["cnbc"] = {"status": "error", "error": str(e)[:300], "failed_at": NOW_ISO}
        return I, C, FP, st
    # percorso Fed: isolato dalle quotazioni (un future mancante non deve bloccare intraday/chiusure)
    try:
        R = fed_R(q)
        if R:
            ff_ts = [q[s]["t"] for s in q if s.startswith("@FF.") and q[s].get("t")]
            ts = (q.get("@FF.1") or {}).get("t") or (max(ff_ts) if ff_ts else NOW_ISO)
            today_ny = NOW.astimezone(NY).date().isoformat()
            # stessi orizzonti della pagina (v2/v3): media del mese tra 3/6/12 mesi, 9 mesi interpolato se manca il mese
            t0 = NOW.astimezone(ZoneInfo("Europe/Rome")).date().isoformat()[:7]
            r = {n: R.get(ym_add(t0, n)) for n in (3, 6, 12)}
            r9 = (r[6] + r[12]) / 2 if r[6] is not None and r[12] is not None else None
            hz = [r[3], r[6], round(r9, 4) if r9 is not None else None, r[12]]
            days = FP.get("days", {})
            if ts > NOW_ISO: ts = NOW_ISO
            if all(v is not None for v in hz) and NOW.astimezone(NY).weekday() < 5:
                days[today_ny] = {"hz": hz, "R": R, "ts": ts}
            intr = [x for x in FP.get("intraday", []) if isinstance(x.get("ts"), str) and x["ts"] >= cut]
            if not intr or intr[-1]["ts"] != ts: intr.append({"ts": ts, "R": R})
            FP = {"schema": "fxdesk.fed-path/1", "updated": NOW_ISO, "source": "Future Fed Funds 30 giorni via CNBC (proxy, ritardato); tasso implicito = 100 − prezzo", "kind": "proxy",
                  "hz_note": "hz = [3m, 6m, 9m (media 6m-12m, come nella pagina), 12m]: media implicita del mese a +n mesi; giorno = ultima istantanea della seduta (data di New York)",
                  "days": dict(sorted(days.items())), "intraday": intr}
        st["fed_path"] = {"status": "ok" if R else "error", **({} if R else {"error": "nessun future Fed Funds nella risposta CNBC"})}
    except Exception as e:
        log("ERRORE percorso Fed", e); st["fed_path"] = {"status": "error", "error": str(e)[:300], "failed_at": NOW_ISO}
    return I, C, FP, st

# ------------------------------------------------------------------ SEB Macro & FICC (opinione di banca, non dato ufficiale)
# API pubblica usata dal sito: GET /mapi/v2/reports?reporttype=...&nbrows=N  e  /mapi/v2/reports/{id}
# Si interroga poche volte al giorno (run completo + una volta al mattino). Nessuna sintesi nostra: solo titolo, data, link e citazione letterale.
SEB_API = "https://research.sebgroup.com/mapi/v2/reports"
SEB_PAGE = "https://research.sebgroup.com/macro-ficc/reports/{id}"
# serie richieste dal brief + altre note G10 FX pubblicate da SEB (tipi ufficiali dell'API)
SEB_PRIMARY = ["FX Radar", "FX Pilot", "Short-term fair values"]
SEB_OTHER = ["SEB FI & FX Strategy", "FX Ringside", "FX positioning", "FX Quant and Positioning Weekly", "FX Seasonality", "FX trade recommendation"]
SEB_HORIZON = {
    "FX Radar": "breve periodo; analisi tecnica sui driver G10 (momentum, posizionamento, stagionalità)",
    "FX Pilot": "medio periodo (temi da trimestre). In alcuni numeri SEB titola una sezione «G10 FX - The Big Picture»",
    "Short-term fair values": "breve periodo (fair value G10 e Asia); il commento è spesso nei grafici in allegato",
    "SEB FI & FX Strategy": "nota periodica su tassi e valute; SEB non dichiara un orizzonte fisso",
    "FX Ringside": "nota FX; orizzonte non dichiarato in modo fisso",
    "FX positioning": "nota sul posizionamento FX; orizzonte non dichiarato in modo fisso",
    "FX Quant and Positioning Weekly": "nota settimanale su posizionamento; orizzonte non dichiarato in modo fisso",
    "FX Seasonality": "nota sulla stagionalità FX; orizzonte non dichiarato in modo fisso",
    "FX trade recommendation": "nota FX; orizzonte non dichiarato in modo fisso",
}
# lista di riserva, usata solo se l'API è bloccata o richiede login. Link verificati HTTP 200 il 7/12/2026. Senza estratti.
SEB_MANUAL = [
    {"id": 84251, "title": "Mature Cycle Rollercoaster", "report_type": "FX Pilot", "date": "2026-12-02", "url": "https://research.sebgroup.com/macro-ficc/reports/84251"},
    {"id": 84107, "title": "France: Fiscal adjustment or escalating confrontation?", "report_type": "SEB FI & FX Strategy", "date": "2026-11-27", "url": "https://research.sebgroup.com/macro-ficc/reports/84107"},
    {"id": 80414, "title": "Update on G10 and Asian FX", "report_type": "Short-term fair values", "date": "2026-09-01", "url": "https://research.sebgroup.com/macro-ficc/reports/80414"},
    {"id": 77091, "title": "A quick update on the main G10 technical drivers", "report_type": "FX Radar", "date": "2026-06-02", "url": "https://research.sebgroup.com/macro-ficc/reports/77091"},
    {"id": 72402, "title": "Cyclical recovery meets structural constraints", "report_type": "FX Pilot", "date": "2026-02-10", "url": "https://research.sebgroup.com/macro-ficc/reports/72402"},
]

def seb_plain(html_txt):
    s = re.sub(r"(?i)<br\s*/?>", "\n", html_txt or "")
    s = re.sub(r"(?i)</(p|li|h[1-6]|div|tr)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n[ \t]+", "\n", s)
    s = re.sub(r"\n{2,}", "\n", s)
    return s.strip()

_PAIR = re.compile(r"EUR\s*/\s*USD|EURUSD|EUR-USD|GBP\s*/\s*USD|GBPUSD|GBP-USD|EUR\s*/\s*GBP", re.I)
_CCY = re.compile(r"\b(?:EUR|GBP|USD)\b|\beuros?\b|\bdollars?\b|\bsterling\b|\bsterlina\b", re.I)

def seb_mentions(blob):
    return {
        "eurusd": bool(re.search(r"EUR\s*/\s*USD|EURUSD|EUR-USD", blob, re.I)),
        "gbpusd": bool(re.search(r"GBP\s*/\s*USD|GBPUSD|GBP-USD", blob, re.I)),
        "eur": bool(re.search(r"\bEUR\b|\beuros?\b", blob, re.I)),
        "gbp": bool(re.search(r"\bGBP\b|\bsterling\b|\bsterlina\b", blob, re.I)),
        "usd": bool(re.search(r"\bUSD\b|\bdollars?\b", blob, re.I)),
    }

def seb_excerpt(plain):
    """1-2 frasi letterali che citano EUR/USD, EUR, GBP o USD. Nessuna riscrittura."""
    if not plain: return None
    parts = []
    for block in re.split(r"\n+", plain):
        block = block.strip(" -•*\t")
        if not block: continue
        bits = re.split(r"(?<=[.!?])\s+(?=[A-Z(\"“])", block)
        parts.extend(b.strip() for b in bits if b.strip())
    hits = [p for p in parts if _PAIR.search(p) or _CCY.search(p)]
    # preferisci le frasi con il pair, poi le altre, ma nell'ordine del testo
    # scarta didascalie tipo "Misvaluations EUR vs ccy" (niente verbo, niente frase)
    def useful(p):
        return len(p) >= 60 or bool(_PAIR.search(p) and len(p) >= 40)
    hits = [p for p in hits if useful(p)]
    pref = [p for p in hits if _PAIR.search(p)] or hits
    if not pref: return None
    first = pref[0]
    out = [first]
    # seconda frase: una su GBP o sul pair, se c'è, per non perdere la sterlina quando la prima parla di EUR/USD
    rest = [p for p in hits if p != first]
    gbp = [p for p in rest if re.search(r"GBP\s*/\s*USD|GBPUSD|\bGBP\b|sterling", p, re.I)]
    nxt = (gbp[0] if gbp else None) or (rest[0] if rest else None)
    if nxt: out.append(nxt)
    text = " ".join(out)
    if len(text) > 420:
        text = text[:417].rsplit(" ", 1)[0] + "…"
    return text

def seb_date(iso):
    if not iso: return None
    # "2026-12-02T10:54:01.16+01:00" o con frazione lunga
    m = re.match(r"(\d{4}-\d{2}-\d{2})T", iso)
    return m.group(1) if m else iso[:10]

def seb_item(r):
    typ = (r.get("reportType") or r.get("heading") or "").strip()
    title = (r.get("title") or "").strip()
    plain = seb_plain(r.get("text") or "")
    blob = " ".join([title, typ, plain])
    men = seb_mentions(blob)
    excerpt = seb_excerpt(plain)
    aid = r.get("articleId")
    pub = r.get("publishedDate") or ""
    return {
        "id": aid,
        "title": title,
        "heading": (r.get("heading") or typ).strip(),
        "report_type": typ,
        "horizon": SEB_HORIZON.get(typ, "orizzonte non dichiarato in modo fisso"),
        "date": seb_date(pub),
        "published": pub,
        "url": SEB_PAGE.format(id=aid),
        "mentions": men,
        "focus_g10": any(men.values()),
        "excerpt": excerpt,
        "has_attachment": bool(r.get("attachment")),
    }

def seb_list(report_type, n=2):
    q = urllib.parse.urlencode({"reporttype": report_type, "nbrows": n})
    time.sleep(0.8)  # cortesia: una richiesta alla volta
    d = json.loads(get(SEB_API + "?" + q, timeout=30, tries=2))
    if not isinstance(d, dict) or "reports" not in d:
        raise RuntimeError(f"SEB: risposta inattesa per {report_type}")
    return d.get("reports") or []

def seb_blocked(err):
    t = str(err).lower()
    return any(k in t for k in ("401", "403", "login", "unauthorized", "forbidden", "access denied"))

def run_seb():
    old = load("seb.json", {})
    try:
        seen, rows = set(), []
        for typ, n in [(t, 2) for t in SEB_PRIMARY] + [(t, 1) for t in SEB_OTHER]:
            try:
                for r in seb_list(typ, n):
                    aid = r.get("articleId")
                    if not aid or aid in seen: continue
                    seen.add(aid)
                    rows.append(seb_item(r))
            except Exception as e:
                if typ in SEB_PRIMARY:
                    raise
                log("SEB tipo secondario saltato", typ, e)
        # solo report recenti per le serie secondarie (le serie principali restano, anche se vecchie: è l'ultimo numero)
        cut = (NOW.date() - dt.timedelta(days=400)).isoformat()
        rows = [r for r in rows if r.get("report_type") in SEB_PRIMARY or (r.get("date") or "") >= cut]
        rows.sort(key=lambda x: x.get("date") or "", reverse=True)
        if not rows:
            raise RuntimeError("SEB: nessun report restituito")
        return {"schema": "fxdesk.seb/1", "kind": "opinion", "mode": "api",
                "source": "SEB Macro & FICC Research, API pubblica research.sebgroup.com/mapi/v2/reports",
                "url": "https://research.sebgroup.com/macro-ficc",
                "note": "Opinione di banca, non dato ufficiale, fuori dal punteggio. Gli estratti sono citazioni letterali del testo pubblicato da SEB; nessuna sintesi nostra.",
                "fetched": NOW_ISO, "status": "ok", "error": None, "reports": rows}
    except Exception as e:
        log("ERRORE SEB", e)
        if old.get("reports") and old.get("mode") == "api":
            old = dict(old); old["status"] = "error"; old["error"] = str(e)[:300]; old["failed_at"] = NOW_ISO
            return old
        # fallback: lista manuale, senza estratti
        rows = []
        for m in SEB_MANUAL:
            typ = m["report_type"]
            rows.append({**m, "heading": typ, "horizon": SEB_HORIZON.get(typ, ""), "published": None,
                         "mentions": {}, "focus_g10": None, "excerpt": None, "has_attachment": None})
        return {"schema": "fxdesk.seb/1", "kind": "opinion", "mode": "manual",
                "source": "lista manuale di link verificati (l'API SEB non era leggibile)",
                "url": "https://research.sebgroup.com/macro-ficc",
                "note": "Opinione di banca, non dato ufficiale, fuori dal punteggio. Lista curata a mano: solo titolo, data e link, senza estratto.",
                "fetched": NOW_ISO, "status": "error",
                "error": str(e)[:300], "reports": rows}

def should_fetch_seb(mode, last_iso):
    if mode == "full":
        return True
    # una volta al mattino (06:00-08:59 UTC ≈ 07-10 Roma d'inverno), se oggi non è già stato scaricato
    morning = 6 <= NOW.hour <= 8
    if not morning:
        return False
    if not last_iso:
        return True
    try:
        last = dt.datetime.fromisoformat(last_iso.replace("Z", "+00:00"))
        return last.astimezone(ZoneInfo("Europe/Rome")).date() < NOW.astimezone(ZoneInfo("Europe/Rome")).date()
    except Exception:
        return True

def stage(src, name, fn):
    """Esegue una fase isolata: un errore imprevisto viene registrato in status.json e il run prosegue."""
    try:
        fn(); src.pop("stage_" + name, None); return True
    except Exception as e:
        import traceback; traceback.print_exc()
        log("ERRORE fase", name, e); src["stage_" + name] = {"status": "error", "error": f"{type(e).__name__}: {e}"[:300], "failed_at": NOW_ISO}
        return False

def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "full").strip()
    status = load("status.json", {"sources": {}})
    src = status.get("sources", {}); changed = []
    def intraday():
        I, C, FP, st = run_intraday(); src.update(st)
        for name, obj, compact in (("intraday.json", I, True), ("daily-closes.json", C, True), ("fed-path.json", FP, False)):
            if obj.get("schema") and dump(name, obj, compact): changed.append(name)
    stage(src, "intraday", intraday)
    def statements():
        S = run_statements()
        src.update({f"statements_{k}": v for k, v in S["status"].items()})
        if dump("statements.json", S): changed.append("statements.json")
    stage(src, "statements", statements)
    def seb():
        last_seb = (load("seb.json", {}) or {}).get("fetched") or (load("seb.json", {}) or {}).get("updated")
        if should_fetch_seb(mode, last_seb):
            SB = run_seb()
            src["seb"] = {"status": SB.get("status"), "mode": SB.get("mode"), "n": len(SB.get("reports") or []), **({"error": SB["error"]} if SB.get("error") else {})}
            if dump("seb.json", SB): changed.append("seb.json")
            status["last_seb_run"] = NOW_ISO
    stage(src, "seb", seb)
    def ecb_fix():
        # fixing BCE (14:15 CET): nei run intraday, se manca il fixing di oggi, riscarica solo i cambi di riferimento
        E0 = load("ecb.json", {}); lastx = (((E0.get("series") or {}).get("EXR/D.USD.EUR.SP00.A") or {}).get("last") or {}).get("p")
        if mode != "full" and E0 and NOW.weekday() < 5 and NOW.hour * 60 + NOW.minute >= 13 * 60 + 20 and (lastx or "") < NOW.date().isoformat():
            E = run_ecb("EXR/")
            if dump("ecb.json", E, True): changed.append("ecb.json")
    stage(src, "ecb_fix", ecb_fix)
    last_slow = status.get("last_slow_run")
    slow_age_h = (NOW - dt.datetime.fromisoformat(last_slow.replace("Z", "+00:00"))).total_seconds() / 3600 if last_slow else 1e9
    if mode == "full" or slow_age_h >= SLOW_MAX_H:
        def market():
            M = run_market()
            for k, v in M["series"].items(): src["market_" + k] = {"status": v["status"], "last": (v.get("last") or {}).get("p"), **({"error": v["error"]} if v.get("error") else {})}
            if dump("market.json", M, True): changed.append("market.json")
        def ecbm():
            E = run_ecb(); src.update({"ecb_mirror": {"status": "ok" if all(v["status"] == "ok" for v in E["series"].values()) else "error", "errors": [k for k, v in E["series"].items() if v["status"] != "ok"]}})
            if dump("ecb.json", E, True): changed.append("ecb.json")
        def cftc():
            CF = run_cftc(); src.update({f"cftc_{k}": v for k, v in CF["status"].items()})
            if dump("cftc.json", CF, True): changed.append("cftc.json")
        def g8():
            import g8 as G8
            G, st = G8.run_g8(); src.update(st)
            if dump("g8.json", G, True): changed.append("g8.json")
        def hist():
            import g8 as G8
            H, st = G8.run_hist(); src.update(st)
            if dump("hist.json", H, True): changed.append("hist.json")
        for n, fn in (("market", market), ("ecb_mirror", ecbm), ("cftc", cftc), ("g8", g8), ("hist", hist)): stage(src, n, fn)
        status["last_slow_run"] = NOW_ISO
    if mode == "full": status["last_full_run"] = NOW_ISO
    status.update({"schema": "fxdesk.status/1", "last_run": NOW_ISO, "last_mode": mode, "sources": src, "changed_last_run": changed})
    if changed: status["last_data_change"] = NOW_ISO
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "status.json"), "w") as f: json.dump(status, f, ensure_ascii=False, indent=1)
    errs = sorted(k for k, v in src.items() if isinstance(v, dict) and v.get("status") == "error")
    log("modalità", mode, "file cambiati:", changed or "nessuno", "| fonti in errore:", errs or "nessuna")
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f: f.write(f"changed={'1' if changed else '0'}\n")

if __name__ == "__main__":
    import urllib.parse
    main()

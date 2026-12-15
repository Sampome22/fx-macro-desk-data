#!/usr/bin/env python3
"""FX Macro Desk — dati G8 (USD, EUR, GBP, JPY, CHF, CAD, AUD, NZD) -> data/g8.json.
Solo fonti ufficiali gratuite (banche centrali, istituti di statistica, FRED/St. Louis Fed, BIS).
Ogni serie è isolata: se una fonte fallisce si registra l'errore e si conserva l'ultimo valore buono con la sua data.
Nessun numero inventato: ciò che non è disponibile non viene scritto (la pagina mostra "dato non disponibile")."""
import csv, io, json, re, time, datetime as dt
import fetch as F  # riusa get/load/merge_pts/fred/iadb/ecb/log

def _bis(area, start):
    t = F.get(f"https://stats.bis.org/api/v1/data/WS_CBPOL/D.{area}/all?startPeriod={start}&format=csv", ua=F.BOT_UA)
    pts = []
    for r in csv.DictReader(io.StringIO(t)):
        try:
            v = float(r["OBS_VALUE"])
            if v == v: pts.append({"p": r["TIME_PERIOD"], "v": v})
        except (ValueError, KeyError, TypeError): pass
    if not pts: raise RuntimeError(f"BIS {area}: nessuna osservazione")
    return pts

def _snb(cube, key, start):
    t = F.get(f"https://data.snb.ch/api/cube/{cube}/data/csv/en?fromDate={start}", ua=F.BOT_UA)
    pts = []
    for r in csv.reader(io.StringIO(t.lstrip("\ufeff")), delimiter=";"):
        if len(r) >= 3 and r[1] == key and r[2] not in ("", None):
            try: pts.append({"p": r[0], "v": float(r[2])})
            except ValueError: pass
    if not pts: raise RuntimeError(f"SNB {cube}/{key}: nessuna osservazione")
    return pts

def _boc(sid, start):
    d = json.loads(F.get(f"https://www.bankofcanada.ca/valet/observations/{sid}/json?start_date={start}", ua=F.BOT_UA))
    pts = []
    for o in d.get("observations", []):
        try: pts.append({"p": o["d"], "v": float(o[sid]["v"])})
        except (KeyError, ValueError, TypeError): pass
    if not pts: raise RuntimeError(f"BoC Valet {sid}: nessuna osservazione")
    return pts

def _statcan(vec, start):
    end = F.NOW.date().isoformat()
    d = json.loads(F.get(f"https://www150.statcan.gc.ca/t1/wds/rest/getDataFromVectorByReferencePeriodRange?vectorIds=%22{vec}%22&startRefPeriod={start}&endReferencePeriod={end}", ua=F.BOT_UA))
    pts = [{"p": o["refPer"][:7], "v": float(o["value"])} for o in d[0]["object"]["vectorDataPoint"] if o.get("value") is not None]
    if not pts: raise RuntimeError(f"StatCan v{vec}: nessuna osservazione")
    return pts

def _abs(flow, key, start):
    t = F.get(f"https://data.api.abs.gov.au/rest/data/ABS,{flow}/{key}?startPeriod={start}", headers={"Accept": "application/vnd.sdmx.data+csv;version=1.0.0"}, ua=F.BOT_UA)
    pts = []
    for r in csv.DictReader(io.StringIO(t)):
        try: pts.append({"p": r["TIME_PERIOD"], "v": float(r["OBS_VALUE"])})
        except (ValueError, KeyError, TypeError): pass
    if not pts: raise RuntimeError(f"ABS {flow}/{key}: nessuna osservazione")
    return sorted(pts, key=lambda o: o["p"])

def _eurostat(ds, params):
    d = json.loads(F.get(f"https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{ds}?{params}", ua=F.BOT_UA))
    idx = d["dimension"]["time"]["category"]["index"]; inv = {v: k for k, v in idx.items()}
    pts = [{"p": inv[int(i)], "v": float(v)} for i, v in d["value"].items() if int(i) in inv]
    if not pts: raise RuntimeError(f"Eurostat {ds}: nessuna osservazione")
    return sorted(pts, key=lambda o: o["p"])

def _ons(path):
    d = json.loads(F.get(f"https://www.ons.gov.uk/{path}/data", ua=F.BOT_UA))
    rows = d.get("months") or d.get("quarters") or []
    pts = []
    for r in rows:
        try:
            if r.get("month"):
                m = ["January","February","March","April","May","June","July","August","September","October","November","December"].index(r["month"]) + 1
                p = f"{r['year']}-{m:02d}"
            else:
                p = f"{r['year']}-{r['quarter']}"
            pts.append({"p": p, "v": float(r["value"])})
        except (ValueError, KeyError): pass
    if not pts: raise RuntimeError(f"ONS {path}: nessuna osservazione")
    return pts

def _mof():
    """Rendimenti JGB ufficiali (Ministero delle Finanze del Giappone): mese corrente + storico."""
    out = {}
    for url in ["https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv",
                "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv"]:
        try: t = F.get(url, ua=F.BOT_UA, tries=2)
        except Exception as e:
            if "historical" in url: continue
            raise
        rows = list(csv.reader(io.StringIO(t)))
        hdr = next((r for r in rows if r and r[0].strip() == "Date"), None)
        if not hdr: continue
        i2, i10 = hdr.index("2Y"), hdr.index("10Y")
        for r in rows:
            m = re.match(r"(\d{4})/(\d{1,2})/(\d{1,2})$", (r[0] if r else "").strip())
            if not m: continue
            p = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
            for k, i in (("2y", i2), ("10y", i10)):
                try: out.setdefault(k, {})[p] = float(r[i])
                except (ValueError, IndexError): pass
    if not out.get("2y"): raise RuntimeError("MOF JGB: nessuna osservazione")
    return {k: [{"p": p, "v": v} for p, v in sorted(d.items())] for k, d in out.items()}

def _yoy(pts, lag=12):
    m = {o["p"]: o["v"] for o in pts}; out = []
    for o in pts:
        p = o["p"]
        if len(p) == 7:
            y, mm = int(p[:4]), int(p[5:7]); q = f"{y-1}-{mm:02d}" if lag == 12 else None
        else: q = None
        if q and q in m and m[q]: out.append({"p": p, "v": round((o["v"] / m[q] - 1) * 100, 2)})
    if not out: raise RuntimeError("variazione a/a: dati insufficienti")
    return out

def _qoq(pts):
    out = []
    for a, b in zip(pts, pts[1:]):
        if a["v"]: out.append({"p": b["p"], "v": round((b["v"] / a["v"] - 1) * 100, 2)})
    if not out: raise RuntimeError("variazione t/t: dati insufficienti")
    return out

def _q(p):  # 2026-07-01 -> 2026-Q3 ; 2026-07 -> 2026-Q3
    if re.match(r"^\d{4}-Q\d$", p): return p
    y, m = int(p[:4]), int(p[5:7]); return f"{y}-Q{(m - 1) // 3 + 1}"

def _ons_gdp():
    best = None
    for ds in ("pn2", "qna"):
        try:
            pts = _ons(f"economy/grossdomesticproductgdp/timeseries/ihyq/{ds}")
            if best is None or pts[-1]["p"] > best[-1]["p"]: best = pts
        except Exception as e:
            F.log("ONS IHYQ", ds, e)
    if not best: raise RuntimeError("ONS IHYQ: nessun dataset leggibile")
    return best

def _market(key):
    s = (F.load("market.json", {}) or {}).get("series", {}).get(key) or {}
    if not s.get("pts"): raise RuntimeError(f"market.json/{key} vuoto")
    return s["pts"]

def _ecb_dfr(s):
    return F.ecb("FM/D.U2.EUR.4F.KR.DFR.LEV", s)

def specs():
    d400, d3y, m3y = F.days_ago(420), F.days_ago(3 * 365), F.days_ago(3 * 365 + 400)[:7]
    S = []
    def add(key, ccy, label, unit, freq, kind, source, url, fn, since=None, note=""):
        S.append(dict(key=key, ccy=ccy, label=label, unit=unit, freq=freq, kind=kind, source=source, url=url, fn=fn, since=since, note=note))
    # ---- tassi ufficiali
    add("rate_usd", "USD", "Fed funds, limite superiore del corridoio", "%", "giornaliera", "off", "Federal Reserve via FRED (DFEDTARU)", "https://fred.stlouisfed.org/series/DFEDTARU", lambda: F.fred("DFEDTARU", d3y), d3y)
    add("rate_usd_lo", "USD", "Fed funds, limite inferiore del corridoio", "%", "giornaliera", "off", "Federal Reserve via FRED (DFEDTARL)", "https://fred.stlouisfed.org/series/DFEDTARL", lambda: F.fred("DFEDTARL", d3y), d3y)
    add("rate_eur", "EUR", "BCE, tasso sui depositi (DFR)", "%", "giornaliera", "off", "BCE Data Portal FM/D.U2.EUR.4F.KR.DFR.LEV", "https://data.ecb.europa.eu/", lambda: _ecb_dfr(d3y), d3y)
    add("rate_gbp", "GBP", "Bank Rate", "%", "giornaliera", "off", "Bank of England, IADB IUDBEDR", "https://www.bankofengland.co.uk/monetary-policy/the-interest-rate-bank-rate", lambda: F.iadb("IUDBEDR", d3y), d3y)
    add("rate_jpy", "JPY", "BoJ, obiettivo tasso call overnight (BIS)", "%", "giornaliera", "off", "BIS WS_CBPOL (dati Bank of Japan)", "https://data.bis.org/topics/CBPOL", lambda: _bis("JP", d3y), d3y, "La BIS aggiorna con alcuni giorni di ritardo: la pagina confronta con l'ultima decisione verificata.")
    add("rate_chf", "CHF", "Tasso guida BNS (SNB policy rate)", "%", "giornaliera", "off", "SNB data portal, cubo snbgwdzid (LZ)", "https://data.snb.ch/en/topics/ziredev", lambda: _snb("snbgwdzid", "LZ", d3y), d3y)
    add("rate_cad", "CAD", "BoC, obiettivo tasso overnight", "%", "giornaliera", "off", "Bank of Canada Valet V39079", "https://www.bankofcanada.ca/rates/interest-rates/", lambda: _boc("V39079", d3y), d3y)
    add("rate_aud", "AUD", "RBA cash rate target (BIS)", "%", "giornaliera", "off", "BIS WS_CBPOL (dati RBA)", "https://www.rba.gov.au/statistics/cash-rate/", lambda: _bis("AU", d3y), d3y, "Il sito RBA blocca i download automatici (403): si usa la BIS, che aggiorna con ritardo.")
    add("rate_nzd", "NZD", "RBNZ Official Cash Rate (BIS)", "%", "giornaliera", "off", "BIS WS_CBPOL (dati RBNZ)", "https://www.rbnz.govt.nz/monetary-policy/about-monetary-policy/the-official-cash-rate", lambda: _bis("NZ", d3y), d3y, "Il sito RBNZ blocca i download automatici (403): si usa la BIS, che aggiorna con ritardo.")
    # ---- rendimenti 2a / 10a (ufficiali dove esiste un'API gratuita)
    add("y2_usd", "USD", "Treasury 2 anni (CMT)", "%", "giornaliera", "off", "US Treasury via FRED (DGS2)", "https://fred.stlouisfed.org/series/DGS2", lambda: F.fred("DGS2", d400), d400)
    add("y10_usd", "USD", "Treasury 10 anni (CMT)", "%", "giornaliera", "off", "US Treasury via FRED (DGS10)", "https://fred.stlouisfed.org/series/DGS10", lambda: F.fred("DGS10", d400), d400)
    BB = "https://api.statistiken.bundesbank.de/rest/data/BBSIS/D.I.ZST.ZI.EUR.S1311.B.A604.{m}.R.A.A._Z._Z.A?format=csv&lang=en&startPeriod={s}"
    def bbk(m):
        t = F.get(BB.format(m=m, s=d400), ua=F.BOT_UA); pts = []
        for r in csv.reader(io.StringIO(t.lstrip("\ufeff"))):
            if r and re.match(r"^\d{4}-\d{2}-\d{2}$", r[0]):
                try: pts.append({"p": r[0], "v": float(r[1])})
                except (ValueError, IndexError): pass
        if not pts: raise RuntimeError("Bundesbank: nessuna osservazione")
        return pts
    add("y2_eur", "EUR", "Bund 2 anni (curva Svensson Bundesbank)", "%", "giornaliera", "off", "Deutsche Bundesbank BBSIS R02XX", "https://www.bundesbank.de/en/statistics/money-and-capital-markets/interest-rates-and-yields", lambda: bbk("R02XX"), d400)
    add("y10_eur", "EUR", "Bund 10 anni (curva Svensson Bundesbank)", "%", "giornaliera", "off", "Deutsche Bundesbank BBSIS R10XX", "https://www.bundesbank.de/en/statistics/money-and-capital-markets/interest-rates-and-yields", lambda: bbk("R10XX"), d400)
    add("y2_gbp", "GBP", "Gilt 2 anni (spot, curva BoE)", "%", "giornaliera", "off", "Bank of England, yield curves (copiato da market.json)", "https://www.bankofengland.co.uk/statistics/yield-curves", lambda: _market("gilt_2y"), d400)
    add("y10_gbp", "GBP", "Gilt 10 anni (par, IADB)", "%", "giornaliera", "off", "Bank of England, IADB IUDMNPY (copiato da market.json)", "https://www.bankofengland.co.uk/boeapps/database/", lambda: _market("gilt_10y"), d400)
    J = {}
    def jgb(k):
        if "x" not in J: J["x"] = _mof()
        return J["x"][k]
    add("y2_jpy", "JPY", "JGB 2 anni", "%", "giornaliera", "off", "Ministero delle Finanze del Giappone (jgbcme.csv)", "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/index.htm", lambda: jgb("2y"), d400)
    add("y10_jpy", "JPY", "JGB 10 anni", "%", "giornaliera", "off", "Ministero delle Finanze del Giappone (jgbcme.csv)", "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/index.htm", lambda: jgb("10y"), d400)
    add("y2_cad", "CAD", "Canada 2 anni (benchmark)", "%", "giornaliera", "off", "Bank of Canada Valet BD.CDN.2YR.DQ.YLD", "https://www.bankofcanada.ca/rates/interest-rates/canadian-bonds/", lambda: _boc("BD.CDN.2YR.DQ.YLD", d400), d400)
    add("y10_cad", "CAD", "Canada 10 anni (benchmark)", "%", "giornaliera", "off", "Bank of Canada Valet BD.CDN.10YR.DQ.YLD", "https://www.bankofcanada.ca/rates/interest-rates/canadian-bonds/", lambda: _boc("BD.CDN.10YR.DQ.YLD", d400), d400)
    # ---- inflazione (a/a %)
    add("cpi_usd", "USD", "CPI USA, a/a (indice non destagionalizzato, come il comunicato BLS)", "%", "mensile", "off", "BLS via FRED (CPIAUCNS)", "https://www.bls.gov/cpi/", lambda: _yoy([{"p": o["p"][:7], "v": o["v"]} for o in F.fred("CPIAUCNS", m3y + "-01")]), m3y)
    add("cpi_eur", "EUR", "HICP area euro, a/a", "%", "mensile", "off", "Eurostat prc_hicp_minr (EA, TOTAL)", "https://ec.europa.eu/eurostat/databrowser/view/prc_hicp_minr/default/table", lambda: _eurostat("prc_hicp_minr", f"geo=EA&coicop18=TOTAL&unit=RCH_A&sinceTimePeriod={m3y}"), m3y)
    add("cpi_gbp", "GBP", "CPI UK, a/a", "%", "mensile", "off", "ONS D7G7 (MM23)", "https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/d7g7/mm23", lambda: _ons("economy/inflationandpriceindices/timeseries/d7g7/mm23"), m3y)
    add("cpi_chf", "CHF", "CPI Svizzera, a/a", "%", "mensile", "off", "UST/BFS via SNB data portal (plkopr, VVP)", "https://data.snb.ch/en/topics/uvo", lambda: _snb("plkopr", "VVP", m3y), m3y)
    add("cpi_cad", "CAD", "CPI Canada, a/a (calcolato dall'indice)", "%", "mensile", "off", "Statistics Canada via Bank of Canada Valet (V41690973)", "https://www.bankofcanada.ca/rates/price-indexes/cpi/", lambda: _yoy([{"p": o["p"][:7], "v": o["v"]} for o in _boc("V41690973", m3y + "-01")]), m3y)
    add("cpi_aud", "AUD", "CPI Australia mensile, a/a", "%", "mensile", "off", "ABS Data API, CPI 3.10001.10.50.M", "https://www.abs.gov.au/statistics/economy/price-indexes-and-inflation", lambda: _abs("CPI", "3.10001.10.50.M", m3y), m3y)
    # ---- disoccupazione (%)
    add("ur_usd", "USD", "Tasso di disoccupazione USA", "%", "mensile", "off", "BLS via FRED (UNRATE)", "https://www.bls.gov/cps/", lambda: [{"p": o["p"][:7], "v": o["v"]} for o in F.fred("UNRATE", m3y + "-01")], m3y)
    add("ur_eur", "EUR", "Disoccupazione area euro (SA)", "%", "mensile", "off", "Eurostat une_rt_m (EA21)", "https://ec.europa.eu/eurostat/databrowser/view/une_rt_m/default/table", lambda: _eurostat("une_rt_m", f"geo=EA21&s_adj=SA&age=TOTAL&sex=T&unit=PC_ACT&sinceTimePeriod={m3y}"), m3y)
    add("ur_gbp", "GBP", "Disoccupazione UK (16+, 3 mesi)", "%", "mensile", "off", "ONS MGSX (LMS)", "https://www.ons.gov.uk/employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms", lambda: _ons("employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms"), m3y)
    add("ur_chf", "CHF", "Disoccupazione registrata Svizzera (SECO, SA)", "%", "mensile", "off", "SECO via SNB data portal (amarbma, S1)", "https://data.snb.ch/en/topics/uvo", lambda: _snb("amarbma", "S1", m3y), m3y, "Disoccupati iscritti agli uffici di collocamento (definizione SECO), non il tasso ILO: è più basso del tasso ILO.")
    add("ur_cad", "CAD", "Disoccupazione Canada (LFS, SA)", "%", "mensile", "off", "Statistics Canada, vettore v2062815", "https://www150.statcan.gc.ca/t1/tbl1/en/tv.action?pid=1410028701", lambda: _statcan(2062815, m3y + "-01"), m3y)
    add("ur_aud", "AUD", "Disoccupazione Australia (SA)", "%", "mensile", "off", "ABS Data API, LF M13.3.1599.20.AUS.M", "https://www.abs.gov.au/statistics/labour/employment-and-unemployment", lambda: _abs("LF", "M13.3.1599.20.AUS.M", m3y), m3y)
    # ---- PIL (t/t %, non annualizzato)
    add("gdp_usd", "USD", "PIL reale USA, t/t (non annualizzato, da GDPC1)", "%", "trimestrale", "off", "BEA via FRED (GDPC1)", "https://www.bea.gov/data/gdp/gross-domestic-product", lambda: [{"p": _q(o["p"]), "v": o["v"]} for o in _qoq(F.fred("GDPC1", m3y + "-01"))], None, "La BEA comunica il dato annualizzato (circa 4 volte questo valore).")
    add("gdp_eur", "EUR", "PIL area euro, t/t (SA)", "%", "trimestrale", "off", "Eurostat namq_10_gdp (EA21, CLV_PCH_PRE)", "https://ec.europa.eu/eurostat/databrowser/view/namq_10_gdp/default/table", lambda: _eurostat("namq_10_gdp", f"geo=EA21&unit=CLV_PCH_PRE&s_adj=SCA&na_item=B1GQ&sinceTimePeriod={m3y[:4]}-Q1"), None)
    add("gdp_gbp", "GBP", "PIL UK, t/t", "%", "trimestrale", "off", "ONS IHYQ (PN2 prima stima, poi QNA)", "https://www.ons.gov.uk/economy/grossdomesticproductgdp/timeseries/ihyq/qna", lambda: _ons_gdp(), None)
    add("gdp_cad", "CAD", "PIL reale Canada, t/t (da indice concatenato)", "%", "trimestrale", "off", "Statistics Canada, vettore v62305752", "https://www150.statcan.gc.ca/t1/tbl1/en/tv.action?pid=3610010401", lambda: [{"p": _q(o["p"]), "v": o["v"]} for o in _qoq(_statcan(62305752, m3y + "-01"))], None, "StatCan comunica anche il dato annualizzato (circa 4 volte questo valore).")
    add("gdp_aud", "AUD", "PIL Australia, t/t (SA, volumi)", "%", "trimestrale", "off", "ABS Data API, ANA_AGG M2.GPM.20.AUS.Q", "https://www.abs.gov.au/statistics/economy/national-accounts", lambda: _abs("ANA_AGG", "M2.GPM.20.AUS.Q", m3y[:4] + "-Q1"), None)
    return S

UNAVAILABLE = {
    "y2_chf/y10_chf": "Svizzera: la BNS ha sospeso il cubo giornaliero dei rendimenti della Confederazione (rendoblid fermo al 2025-07). La pagina usa CNBC CH2Y-CH/CH10Y-CH (proxy).",
    "y2_aud/y10_aud": "Australia: la tabella RBA F2 blocca i download automatici (403). La pagina usa CNBC AU2Y-AU/AU10Y-AU (proxy).",
    "y2_nzd/y10_nzd": "Nuova Zelanda: le tabelle RBNZ B2 bloccano i download automatici (403). La pagina usa CNBC NZ2Y-NZ/NZ10Y-NZ (proxy).",
    "jpy_macro": "Giappone: CPI, disoccupazione e PIL non hanno un'API gratuita senza chiave (e-Stat richiede registrazione). La pagina mostra l'ultimo dato verificato a mano sul sito ufficiale, con data.",
    "nzd_macro": "Nuova Zelanda: Stats NZ richiede una chiave API. La pagina mostra l'ultimo dato verificato a mano su Stats NZ/RBNZ, con data.",
    "gdp_chf": "Svizzera: il PIL trimestrale SECO non ha un'API stabile gratuita: dato non disponibile nel job.",
}

def run_g8():
    old = (F.load("g8.json", {}) or {}).get("series", {})
    out, st = {}, {}
    for s in specs():
        k = s["key"]; o = old.get(k) or {}; t0 = time.time()
        meta = {x: s[x] for x in ("ccy", "label", "unit", "freq", "kind", "source", "url", "note")}
        try:
            pts = s["fn"]()
            pts = sorted({p["p"]: p for p in pts}.values(), key=lambda x: x["p"])
            pts = F.merge_pts(o.get("pts"), pts, s["since"])
            if not pts: raise RuntimeError("nessuna osservazione dopo il filtro")
            out[k] = dict(meta, status="ok", error=None, fetched=F.NOW_ISO, last=pts[-1], pts=pts)
            F.log("g8 ok", k, pts[-1], f"{time.time()-t0:.1f}s")
        except Exception as e:
            F.log("g8 ERRORE", k, e)
            out[k] = dict(meta, status="error", error=str(e)[:300], fetched=o.get("fetched"), last=o.get("last"), pts=o.get("pts", []), failed_at=F.NOW_ISO)
        st["g8_" + k] = {"status": out[k]["status"], "last": (out[k].get("last") or {}).get("p"), **({"error": out[k]["error"]} if out[k].get("error") else {})}
    return {"schema": "fxdesk.g8/1", "updated": F.NOW_ISO, "unavailable": UNAVAILABLE, "series": out}, st

# ---- storici giornalieri CNBC (proxy) letti dal server: la pagina non deve fare 15 richieste dal browser (CORS/limiti)
CNBC_HASH = "9e1670c29a10707c417a1efd327d4b2b1d456b77f1426e7e84fb7d399416bb6b"
HIST_SYMS = ["EUR=", "GBP=", "JPY=", "CHF=", "CAD=", "AUD=", "NZD=", "CH2Y-CH", "CH10Y-CH", "AU2Y-AU", "AU10Y-AU", "NZ2Y-NZ", "NZ10Y-NZ", "@CL.1", "@HG.1"]
def _cnbc_hist(sym):
    import urllib.parse
    v = urllib.parse.quote(json.dumps({"symbol": sym, "timeRange": "1Y"})); e = urllib.parse.quote(json.dumps({"persistedQuery": {"version": 1, "sha256Hash": CNBC_HASH}}))
    d = json.loads(F.get(f"https://webql-redesign.cnbcfm.com/graphql?operationName=getQuoteChartData&variables={v}&extensions={e}", headers={"Origin": "https://www.cnbc.com", "Referer": "https://www.cnbc.com/"}, tries=2))
    bars = ((d.get("data") or {}).get("chartData") or {}).get("priceBars") or []
    out = {}
    for b in bars:
        try: out[f"{b['tradeTime'][:4]}-{b['tradeTime'][4:6]}-{b['tradeTime'][6:8]}"] = float(str(b["close"]).replace("%", "").replace(",", ""))
        except (KeyError, ValueError, TypeError): pass
    if not out: raise RuntimeError(f"CNBC storico vuoto per {sym}")
    return out

def run_hist():
    old = (F.load("hist.json", {}) or {}).get("series", {}); ser, st = {}, {}
    cut = F.days_ago(400)
    for s in HIST_SYMS:
        try:
            m = {p: v for p, v in (old.get(s) or [])}; m.update(_cnbc_hist(s))
            ser[s] = [[p, m[p]] for p in sorted(m) if p >= cut]; st[s] = "ok"
        except Exception as e:
            ser[s] = old.get(s) or []; st[s] = f"errore: {str(e)[:120]}"
        time.sleep(0.5)
    bad = {k: v for k, v in st.items() if v != "ok"}
    return {"schema": "fxdesk.hist/1", "updated": F.NOW_ISO, "kind": "proxy", "source": "CNBC getQuoteChartData (storico giornaliero 1 anno, non ufficiale, ritardato)", "format": "[data, chiusura]", "status": st, "series": ser}, {"cnbc_hist": {"status": "ok" if len(bad) < len(HIST_SYMS) else "error", **({"missing": sorted(bad)} if bad else {})}}

if __name__ == "__main__":
    G, st = run_g8()
    print(json.dumps({k: v for k, v in st.items() if v["status"] != "ok"}, indent=1))

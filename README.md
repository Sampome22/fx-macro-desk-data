# fx-macro-desk-data

Archivio dati della dashboard **FX Macro Desk** (https://fx-macro-desk-6f0f09ed.deed.page/). Contiene solo dati pubblici e il codice del job: nessuna password o chiave.

Un job GitHub Actions (`.github/workflows/update.yml`) scarica i dati da fonti ufficiali (BoE, BCE, FRED/St. Louis Fed, CFTC, siti Fed/BCE/BoE) e da un proxy di mercato etichettato (feed quotazioni CNBC), e li salva nella cartella `data/`. La pagina legge i file da `https://raw.githubusercontent.com/Sampome22/fx-macro-desk-data/main/data/<file>`.

## Aggiornamento v6 (15/12/2026)
- **8 major**: nuovo file `data/g8.json` (job/g8.py) con tassi ufficiali, rendimenti 2a/10a, CPI, disoccupazione e PIL di USD, EUR, GBP, JPY, CHF, CAD, AUD, NZD da fonti ufficiali gratuite: FRED (Fed/BLS/BEA/Treasury), BCE, Bundesbank, BoE, ONS, Eurostat, Ministero delle Finanze del Giappone, BNS/SNB data portal, Bank of Canada Valet, Statistics Canada, ABS, BIS (tassi BoJ/RBA/RBNZ). Ciò che non ha una fonte gratuita leggibile è elencato in `unavailable`.
- **CFTC**: aggiunti JPY, CHF, CAD, AUD, NZD. **CNBC (proxy)**: aggiunti rendimenti JP/CH/CA/AU/NZ, cambi JPY/CHF/CAD/AUD/NZD, WTI e rame.
- **Ciclo**: GitHub saltava quasi tutti i cron. Ora ogni run programmato esegue `job/loop.sh`: scarica ogni 30 minuti per ~5h30 e fa il run completo dopo le 21:45 UTC; i run successivi restano in coda e riprendono il ciclo.
- **Fasi isolate**: un errore in una fase finisce in `status.json` come `stage_<nome>` senza bloccare le altre. Corretto il bug del percorso Fed (`'>=' not supported between NoneType and str`, dall'11/12).
- `data/g8-score-history.json`: punteggio 8 major e 28 coppie per seduta (regole `fxdesk:g8:v1`), scritto dal run completo.

## Orari (lun-ven)
| Run | UTC | Europe/Rome inverno (UTC+1) | Europe/Rome estate (UTC+2) |
|---|---|---|---|
| Intraday ogni 30 min | 06:00-22:30 | 07:00-23:30 | 08:00-00:30 |
| Completo serale (+ punteggio) | 21:45 | 22:45 | 23:45 |

GitHub può avviare i run programmati con alcuni minuti di ritardo (a volte di più nei momenti di carico). Nessun run nel weekend.

**SEB (opinione):** nel run completo e una volta al mattino (06:00-08:59 UTC). API pubblica `/mapi/v2/reports`. Se l'API fallisce si conserva l'ultimo elenco buono, oppure una lista manuale senza estratti.

**Intraday**: quotazioni CNBC (proxy) di rendimenti USA/Bund/Gilt, TIPS, BTP/OAT, EUR/USD, GBP/USD, VIX, MOVE, Brent e future Fed Funds 1-13 → `intraday.json` (ultimi 10 giorni), `daily-closes.json` (una chiusura per seduta, per sempre), `fed-path.json`; controllo nuovi comunicati Fed/BCE/BoE (il testo viene scaricato solo quando compare un comunicato nuovo). Le fonti ufficiali lente vengono riscaricate se l'ultimo scaricamento ha più di 6 ore; dopo le 14:20 di Roma (13:20 UTC) i cambi di riferimento BCE vengono riscaricati finché non compare il fixing del giorno.
**Completo**: tutte le fonti + snapshot del punteggio (`score-history.json`).
Commit solo se un file dati è cambiato; se è cambiato solo `status.json`, al massimo un commit ogni 2 ore.

## File in `data/`
| File | Contenuto | Tipo |
|---|---|---|
| `market.json` | Gilt 2a (curva BoE), 5a, 10a (IADB), SONIA, Bank Rate, forward OIS SONIA 3/6/9/12m (BoE); €STR, tasso depositi, forward curva AAA 3/6/9/12m (BCE); TIPS 5/10a, breakeven 5/10a, VIX, Brent, WTI, Henry Hub, gas UE mensile (FRED) | ufficiale |
| `cftc.json` | CFTC COT EUR e GBP: legacy (non commerciali) e TFF (dealer, asset manager, leveraged funds, altri), ~5 anni | ufficiale |
| `ecb.json` | Copia delle serie BCE lette dalla pagina (tasso depositi, €STR, curva AAA spot e forward, cambi di riferimento USD e GBP) | ufficiale |
| `statements.json` | Testo dell'ultimo e del penultimo comunicato di politica monetaria Fed, BCE, BoE | ufficiale |
| `intraday.json` | Quotazioni intraday CNBC, ultimi 10 giorni | proxy |
| `daily-closes.json` | Ultima quotazione CNBC vista dal job per seduta (data di New York) | proxy |
| `fed-path.json` | Tassi impliciti dei future Fed Funds per mese, una istantanea per seduta + intraday 10 giorni | proxy (calcolato) |
| `score-history.json` | Un record di punteggio per seduta (schema `fxdesk.score-history/1`), calcolato dalla pagina stessa con le regole predefinite | calcolato |
| `seb.json` | Report pubblici SEB Macro & FICC (FX Radar, FX Pilot, Short-term fair values e note G10 FX recenti): titolo, data, tipo, orizzonte della serie, URL, citazione letterale 1-2 frasi su EUR/USD/EUR/GBP/USD se presente. Opinione di banca, non dato ufficiale. | opinione |
| `status.json` | Ora dell'ultimo run, modalità, stato ed errore per ogni fonte | — |

Ogni serie ha `source`, `url`, `kind` (off/proxy), `status` (ok/error), `error`, `fetched`, `last` (data e valore). Se una fonte fallisce si conserva l'ultimo valore buono con la sua data e l'errore viene registrato.

## Come verificare
- Scheda **Actions** del repository: ogni run ha l'esito (verde/rosso) e il log per fonte.
- `data/status.json`: `last_run` (UTC), `sources.<fonte>.status`.
- Avvio manuale: Actions → `update-data` → **Run workflow** (modalità `full` o `intraday`), oppure `gh workflow run update-data -f mode=full`.

## Limiti
- TTF giornaliero non disponibile gratis: solo la media mensile FMI (via FRED).
- Nessuna curva OIS €STR gratuita: per la BCE si usano €STR e la curva AAA (include premio a termine e spread).
- FRED (TIPS, VIX, energia) arriva con 1 giorno di ritardo; Brent/WTI/Henry Hub spot EIA con alcuni giorni.
- Curve BoE pubblicate entro mezzogiorno del giorno lavorativo successivo; il Gilt 2a è il punto spot della curva stimata (non un rendimento par).
- CNBC è un feed non ufficiale e ritardato: può cambiare o bloccarsi senza preavviso.

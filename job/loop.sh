#!/usr/bin/env bash
# Ciclo intraday dentro un unico run di GitHub Actions.
# Motivo: GitHub avvia i cron con ritardi di ore e ne salta molti (dicembre 2026: 1-3 run al giorno invece di 34).
# Un run che parte resta attivo fino a ~5h30 e scarica i dati ogni 30 minuti; i run programmati successivi restano
# in coda (concurrency) e riprendono il ciclo quando questo finisce. Repository pubblico: minuti Actions gratuiti.
set -u
MAX_SECONDS=${MAX_SECONDS:-19800}   # 5h30
START=$(date +%s)
PW_READY=0
ARG="${1:-loop}"

commit() {
  git config user.name "fx-desk-bot"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
  git add -A data
  if git diff --cached --quiet; then echo "nessun cambiamento"; return 0; fi
  if [ "$(git diff --cached --name-only)" = "data/status.json" ]; then
    last=$(git log -1 --format=%ct -- data/status.json || echo 0); now=$(date +%s)
    if [ $((now - last)) -lt 7200 ]; then echo "solo status.json, ultimo commit < 2h: salto"; git reset -q data/status.json; git checkout -q -- data/status.json 2>/dev/null; return 0; fi
  fi
  git commit -q -m "dati $1 $(date -u +%Y-%m-%dT%H:%MZ)"
  for i in 1 2 3; do git pull -q --rebase && git push -q && return 0; sleep 5; done
  echo "::warning::push fallito"; return 0
}

need_full() {
  # run completo una volta al giorno dopo le 21:45 UTC (chiusura USA), lun-ven
  local hm dow today last
  hm=$((10#$(date -u +%H) * 60 + 10#$(date -u +%M))); dow=$(date -u +%u); today=$(date -u +%F)
  last=$(python3 -c "import json;print((json.load(open('data/status.json')).get('last_full_run') or '')[:10])" 2>/dev/null || echo "")
  [ "$dow" -le 5 ] && [ "$hm" -ge $((21 * 60 + 45)) ] && [ "$last" != "$today" ]
}

while :; do
  mode=intraday
  if [ "$ARG" = "full" ] || need_full; then mode=full; fi
  echo "::group::run $mode $(date -u +%H:%MZ)"
  python job/fetch.py "$mode" || echo "::warning::fetch.py è uscito con errore (le fonti sono isolate, si continua)"
  if [ "$mode" = "full" ]; then
    if [ $PW_READY -eq 0 ]; then
      pip install --quiet playwright==1.49.1 && python -m playwright install --with-deps chromium > /dev/null && PW_READY=1
    fi
    if [ $PW_READY -eq 1 ]; then python job/score_snapshot.py || echo "::warning::snapshot del punteggio fallito"; fi
  fi
  commit "$mode"
  echo "::endgroup::"
  [ "$ARG" != "loop" ] && break
  now=$(date +%s); el=$((now - START)); h=$((10#$(date -u +%H))); dow=$(date -u +%u)
  if [ $el -ge $MAX_SECONDS ] || [ "$dow" -gt 5 ] || [ $h -ge 23 ] || [ $h -lt 5 ]; then echo "fine ciclo (trascorsi ${el}s)"; break; fi
  # dorme fino al prossimo slot :00 / :30 (+2 min)
  s=$(( (1800 - (now % 1800)) + 120 )); echo "attendo ${s}s"; sleep $s
done

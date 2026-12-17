#!/usr/bin/env bash
# One collector run, for cron. Runs from anywhere, loads .env itself, never overlaps itself.
#   crontab:  30 3 * * *  /home/ubuntu/ai-radar/scripts/collect_nightly.sh
#   by hand:  scripts/collect_nightly.sh --days 14
set -euo pipefail
cd "$(dirname "$0")/.."

# a lock file: if last night's run is somehow still going, this one skips instead of piling up
exec 9>/tmp/ai-radar-collect.lock
flock -n 9 || { echo "$(date -u +%FT%TZ) skipped: a run is still going"; exit 0; }

set -a; source .env; set +a          # the same settings the laptop uses, read from this machine's .env
mkdir -p logs
LOG="logs/collect-$(date -u +%Y-%m).log"   # one file per month, so it never grows without end

{
  echo "=== $(date -u +%FT%TZ) start ${*:-}"
  .venv/bin/python common/migrate.py          # schema first: nothing else creates tables
  .venv/bin/python collector/collect.py "$@"
  .venv/bin/python linker/build_edges.py      # link what was just collected
  .venv/bin/python collector/triage_repos.py --limit 100   # ask GitHub about new candidates; promotion stays manual
  echo "=== $(date -u +%FT%TZ) done"
} >> "$LOG" 2>&1

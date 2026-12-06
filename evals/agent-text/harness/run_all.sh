#!/usr/bin/env bash
# RUNROOT: put the runs in a neutral directory (e.g. /tmp/ab-runs), never under a path that names the project.
E="$(cd "$(dirname "$0")" && pwd)"
target=$(date -j -f "%Y-%m-%d %H:%M" "$(date +%Y-%m-%d) 06:42" +%s); now=$(date +%s)
[ "$target" -gt "$now" ] && sleep $(( target - now ))
bash "$E/prep.sh" > "$E/logs/prep.txt" 2>&1
echo "start $(date)" >> "$E/logs/progress.txt"
cut -f1 "$E/runs.tsv" | xargs -P 3 -n 1 "$E/run_retry.sh"
echo "end $(date)" >> "$E/logs/progress.txt"; touch "$E/ALLDONE"

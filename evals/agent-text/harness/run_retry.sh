#!/usr/bin/env bash
# Run one replicate; a run ended by the usage limit is void: wait, start it fresh, again.
E="$(cd "$(dirname "$0")" && pwd)"; id="$1"; mkdir -p "$E/logs/void"
for attempt in $(seq 1 40); do
  "$E/run_one.sh" "$id"
  if grep -q '"api_error_status":429' "$E/logs/$id.jsonl" 2>/dev/null; then
    mv "$E/logs/$id.jsonl" "$E/logs/void/$id.$attempt.jsonl"; sed -i '' "/^$id /d" "$E/logs/done.txt"
    echo "$(date '+%H:%M') $id void (429), attempt $attempt" >> "$E/logs/void.txt"
    sleep 900; "$E/fresh_run.sh" "$id"; continue
  fi
  break
done

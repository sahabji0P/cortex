#!/usr/bin/env bash
# Run one replicate: run_one.sh <id>. Clean env, no MCP, project settings only.
E="$(cd "$(dirname "$0")" && pwd)"; id="$1"
read -r _ task cond rep < <(grep "^$id" "$E/runs.tsv")
cd "$E/runs/w$id" || exit 1
start=$(date +%s)
env -i HOME="$HOME" USER="$USER" LOGNAME="$USER" PATH="$PATH" SHELL=/bin/zsh LANG=en_US.UTF-8 TMPDIR="$TMPDIR" \
  MONGODB_DB_NAME="cortex_eval_$id" \
  timeout 2700 claude -p --model claude-sonnet-5-5 --setting-sources project --strict-mcp-config \
  --mcp-config '{"mcpServers":{}}' --dangerously-skip-permissions \
  --append-system-prompt-file "$E/inject/$id.md" --max-budget-usd 10 \
  --output-format stream-json --verbose -- "$(cat "$E/tasks/$task.md")" \
  < /dev/null > "$E/logs/$id.jsonl" 2> "$E/logs/$id.err"
echo "$id $task $cond $rep exit=$? secs=$(( $(date +%s) - start ))" >> "$E/logs/done.txt"

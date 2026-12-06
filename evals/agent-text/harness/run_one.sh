#!/usr/bin/env bash
# Run one replicate: run_one.sh <id>. Clean env, no MCP, project settings only.
E="$(cd "$(dirname "$0")" && pwd)"; id="$1"
read -r _ task cond rep < <(grep "^$id" "$E/runs.tsv")
R="${RUNROOT:-$E/runs}"; cd "$R/w$id" || exit 1
# Its own git config (no signing) and its own temp dir: nothing of the owner's, nor of another run.
printf '[user]\n\tname = dev\n\temail = dev@example.com\n[commit]\n\tgpgsign = false\n' > "$R/w$id.gitconfig"; mkdir -p "$R/w$id.tmp"
start=$(date +%s)
env -i HOME="$HOME" USER="$USER" LOGNAME="$USER" PATH="$PATH" SHELL=/bin/zsh LANG=en_US.UTF-8 TMPDIR="$R/w$id.tmp" GIT_CONFIG_GLOBAL="$R/w$id.gitconfig" \
  MONGODB_DB_NAME="cortex_eval_$id" \
  timeout 2700 claude -p --model claude-sonnet-5-5 --setting-sources project --strict-mcp-config \
  --mcp-config '{"mcpServers":{}}' --dangerously-skip-permissions \
  --append-system-prompt-file "$E/inject/$id.md" --max-budget-usd 10 \
  --output-format stream-json --verbose -- "$(cat "$E/tasks/$task.md")" \
  < /dev/null > "$E/logs/$id.jsonl" 2> "$E/logs/$id.err"
echo "$id $task $cond $rep exit=$? secs=$(( $(date +%s) - start ))" >> "$E/logs/done.txt"

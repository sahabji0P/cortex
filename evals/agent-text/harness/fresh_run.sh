#!/usr/bin/env bash
# Recreate one run's directory from its condition tree: fresh_run.sh <id>
E="$(cd "$(dirname "$0")" && pwd)"; id="$1"
read -r _ task cond rep < <(grep "^$id" "$E/runs.tsv")
r="${RUNROOT:-$E/runs}/w$id"; rm -rf "$r"; cp -R "$E/trees/$task-$cond" "$r"
( cd "$r" && git init -q && git add -A && git -c user.name=dev -c user.email=dev@example.com -c commit.gpgsign=false commit -qm "initial" && uv sync --all-extras -q )

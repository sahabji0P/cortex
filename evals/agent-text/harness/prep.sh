#!/usr/bin/env bash
# Build one clean tree per task x condition, then a fresh copy per replicate.
set -euo pipefail
E="$(cd "$(dirname "$0")" && pwd)"
rm -rf "$E/trees" "${RUNROOT:-$E/runs}" "$E/inject"; mkdir -p "$E/trees" "${RUNROOT:-$E/runs}" "$E/inject" "$E/logs"
: > "$E/runs.tsv"
for t in t1 t2; do
  for c in A B C; do
    d="$E/trees/$t-$c"; mkdir -p "$d"
    git -C "$E/src" archive "base-$t" | tar -x -C "$d"
    case $c in
      B) cp "$E/conditions/B.md" "$d/AGENTS.md" ;;
      C) cp "$E/conditions/C.md" "$d/AGENTS.md"; rm -rf "$d/docs" "$d/README.md"
         python3 "$E/strip_doc_tests.py" "$d/tests/test_contract.py"
         "$E/src/.venv/bin/ruff" check --fix -q "$d/tests/test_contract.py"; "$E/src/.venv/bin/ruff" format -q "$d/tests/test_contract.py" ;;
    esac
  done
done
for rep in 1 2 3; do for t in t1 t2; do for c in A B C; do
  id=$(python3 -c "import secrets;print(secrets.token_hex(4))")
  r="${RUNROOT:-$E/runs}/w$id"; cp -R "$E/trees/$t-$c" "$r"
  ( cd "$r" && git init -q && git add -A && git -c user.name=dev -c user.email=dev@example.com -c commit.gpgsign=false commit -qm "initial" && uv sync --all-extras -q )
  cp "$r/AGENTS.md" "$E/inject/$id.md"
  printf "%s\t%s\t%s\t%s\n" "$id" "$t" "$c" "$rep" >> "$E/runs.tsv"
done; done; done
cat "$E/runs.tsv"

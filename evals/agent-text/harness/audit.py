#!/usr/bin/env python3
"""Which docs each run opened (Read, or a shell command naming them), and its cost. -> audit.json"""
import json
import re
from pathlib import Path

E = Path(__file__).resolve().parent
DOC = re.compile(r"(AGENTS\.md|README\.md|CLAUDE\.md|docs/[\w.-]+\.md|docs/[\w.-]+\.excalidraw)")
out = {}
for line in (E / "runs.tsv").read_text().splitlines():
    run_id, task, cond, rep = line.split("\t")
    log = E / "logs" / f"{run_id}.jsonl"
    if not log.exists():
        continue
    opened: dict[str, list[str]] = {}
    searched: set[str] = set()
    tools: dict[str, int] = {}
    result = {}
    for raw in log.read_text().splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if ev.get("type") == "result":
            result = ev
        if ev.get("type") != "assistant":
            continue
        for block in ev.get("message", {}).get("content", []):
            if block.get("type") != "tool_use":
                continue
            name, inp = block["name"], block.get("input", {})
            tools[name] = tools.get(name, 0) + 1
            if name == "Read":
                for m in DOC.findall(inp.get("file_path", "")):
                    opened.setdefault(m, []).append("Read")
            elif name == "Bash":
                cmd = inp.get("command", "")
                for m in set(DOC.findall(cmd)):
                    verb = "grep" if re.search(r"\b(grep|rg)\b", cmd) else "shell"
                    opened.setdefault(m, []).append(verb)
                if re.search(r"\b(grep|rg)\b[^|]*\bdocs\b", cmd):
                    searched.add("docs/ (grep)")
            elif name in ("Grep", "Glob"):
                path = inp.get("path", "") or ""
                if "docs" in path or "docs" in inp.get("pattern", "") or "*.md" in str(inp.get("glob", "")):
                    searched.add(f"{name}:{path or '.'} {inp.get('glob', '') or ''}".strip())
            elif name in ("Edit", "Write", "MultiEdit"):
                for m in DOC.findall(inp.get("file_path", "")):
                    opened.setdefault(m, []).append("edit")
    usage = result.get("usage", {})
    out[run_id] = {
        "task": task, "cond": cond, "rep": rep, "opened": opened, "searched": sorted(searched),
        "tools": tools, "turns": result.get("num_turns"), "cost_usd": result.get("total_cost_usd"),
        "secs": round((result.get("duration_ms") or 0) / 1000),
        "input_tokens": usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0),
        "output_tokens": usage.get("output_tokens"), "is_error": result.get("is_error"),
        "stop": result.get("subtype"),
    }
(E / "audit.json").write_text(json.dumps(out, indent=1))
for k, v in out.items():
    print(k, v["task"], v["cond"], v["turns"], v["cost_usd"], sorted(v["opened"]))

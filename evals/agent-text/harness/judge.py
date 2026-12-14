#!/usr/bin/env python3
"""Blinded judge: Codex scores each code diff 0-10 against the task. judge.py -> judge/scores.json"""
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

E = Path(__file__).resolve().parent
J = E / "judge"
SCHEMA = J / "schema.json"
SCHEMA.write_text(json.dumps({
    "type": "object", "additionalProperties": False,
    "required": ["score", "correctness", "edge_cases", "fit", "minimality", "rationale"],
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
        "correctness": {"type": "integer", "minimum": 0, "maximum": 10},
        "edge_cases": {"type": "integer", "minimum": 0, "maximum": 10},
        "fit": {"type": "integer", "minimum": 0, "maximum": 10},
        "minimality": {"type": "integer", "minimum": 0, "maximum": 10},
        "rationale": {"type": "string"},
    },
}))
RUBRIC = """You are grading one anonymous submission for a task in a Python (FastAPI) backend. You see
only the task and the submission's diff of code and tests (docs, commit messages and
names were removed on purpose; do not penalise their absence). Do not run anything; read.

Score each 0-10, then an overall `score` 0-10 that weighs correctness most:
- correctness: does the code do every point the task states, with no bug?
- edge_cases: races, whitespace/case, deleted/worker rules, every error path, as the task asks
- fit: does it follow the surrounding code's patterns and layering, without hacks?
- minimality: only what the task needs; no dead code, no needless churn
Tests in the diff count toward correctness only insofar as they show the behaviour.
Give a 2-4 sentence rationale naming the biggest defect, if any.

=== TASK ===
{task}

=== DIFF ===
{diff}
"""


def judge(label: str) -> tuple[str, dict]:
    task = (E / "tasks" / f"{(J / f'{label}.task').read_text().strip()}.md").read_text()
    diff = (J / f"{label}.diff").read_text()
    out = J / f"{label}.json"
    if not out.exists():
        subprocess.run(
            ["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "-C", str(J),
             "--output-schema", str(SCHEMA), "-o", str(out), "-"],
            input=RUBRIC.format(task=task, diff=diff or "(empty: no code was changed)"),
            text=True, capture_output=True, timeout=900,
        )
    try:
        return label, json.loads(out.read_text())
    except Exception as e:  # noqa: BLE001
        return label, {"error": str(e)}


labels = sorted(p.stem for p in J.glob("s*.diff"))
with ThreadPoolExecutor(4) as pool:
    scores = dict(pool.map(judge, labels))
(J / "scores.json").write_text(json.dumps(scores, indent=1))
for k, v in scores.items():
    print(k, v.get("score"), v.get("error", ""))

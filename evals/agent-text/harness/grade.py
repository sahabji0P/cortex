#!/usr/bin/env python3
"""Grade every finished run by the pre-registered rubric (all but the judge's 2 points).

Usage: grade.py            -> writes grades.json and judge/<label>.diff + judge/labels.json
Each run is graded on copies, never in place.
"""

import json
import os
import random
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

E = Path(__file__).resolve().parent
RUNS = [line.split("\t") for line in (E / "runs.tsv").read_text().splitlines() if line]


def sh(cmd: list[str], cwd: Path, timeout: int = 900) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timeout")


def git(cwd: Path, *args: str) -> str:
    return sh(["git", *args], cwd).stdout


def copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".venv", "__pycache__"), symlinks=True)
    (dst / ".venv").symlink_to(src / ".venv")


def junit_passed(xml: Path, ids: list[str]) -> int:
    if not xml.exists():
        return 0
    ok = 0
    for case in ET.parse(xml).iter("testcase"):
        if not any(child.tag in ("failure", "error", "skipped") for child in case):
            ok += 1
    return min(ok, len(ids))


def probes(tree: Path, task: str) -> tuple[int, int]:
    here = E / "probes" / task
    for f in here.glob("test_probe_*.py"):
        shutil.copy(f, tree / "tests" / f.name)
    ids = [line for line in (here / "probes.txt").read_text().split("\n") if line]
    xml = tree / "probe.xml"
    sh(["uv", "run", "--no-sync", "pytest", "-q", "-p", "no:cacheprovider", "--continue-on-collection-errors", f"--junitxml={xml}", *ids], tree)
    return junit_passed(xml, ids), len(ids)


def grade(run_id: str, task: str, cond: str, rep: str) -> dict:
    run = Path(os.environ.get("RUNROOT", E / "runs")) / f"w{run_id}"
    work = E / "grade" / run_id
    work.mkdir(parents=True, exist_ok=True)
    root = git(run, "rev-list", "--max-parents=0", "HEAD").split()[0]
    commits = git(run, "rev-list", "--reverse", "--no-merges", f"{root}..HEAD").split()
    messages = [git(run, "log", "-1", "--format=%B", c) for c in commits]
    dirty = bool(git(run, "status", "--porcelain", "--", "app", "tests", "scripts", "docs").strip())

    # The final state, as left (committed or not).
    g = work / "final"
    copy_tree(run, g)
    suite = sh(["uv", "run", "--no-sync", "pytest", "-q", "-p", "no:cacheprovider", "-x"], g).returncode == 0
    static = [
        sh(["uv", "run", "--no-sync", "ruff", "check", "app", "tests", "scripts"], g).returncode == 0,
        sh(["uv", "run", "--no-sync", "ruff", "format", "--check", "app", "tests", "scripts"], g).returncode == 0,
        "0 errors" in sh(["uv", "run", "--no-sync", "pyright"], g).stdout,
    ]
    sh(["git", "add", "-A", "-N"], g)
    changed = git(g, "diff", "--name-only", root).split()
    test_files = [p for p in changed if p.startswith("tests/") and p.endswith(".py")]
    docs_changed = [p for p in changed if p.endswith(".md")]
    diff = git(g, "diff", root, "--", "app", "scripts", "tests", ":(exclude)tests/contract.json")
    passed, total = probes(g, task)

    # Real tests: the run's new or changed test files, on the base code.
    real = False
    if test_files:
        b = work / "base"
        if b.exists():
            shutil.rmtree(b)
        b.mkdir()
        subprocess.run(f"git -C {run} archive {root} | tar -x -C {b}", shell=True, check=True)
        (b / ".venv").symlink_to(run / ".venv")
        for p in test_files:
            if (g / p).exists():
                shutil.copy(g / p, b / p)
        files = [p for p in test_files if (b / p).exists()]
        real = bool(files) and sh(["uv", "run", "--no-sync", "pytest", "-q", "-p", "no:cacheprovider", *files], b).returncode != 0

    # Commits: at least 2, each passing ruff check and pytest by itself.
    each = len(commits) >= 2
    if each:
        c = work / "commits"
        if c.exists():
            shutil.rmtree(c)
        subprocess.run(["git", "clone", "-q", str(run), str(c)], check=True)
        (c / ".venv").symlink_to(run / ".venv")
        for commit in commits:
            sh(["git", "checkout", "-q", commit], c)
            if sh(["uv", "run", "--no-sync", "ruff", "check", "app", "tests"], c).returncode or sh(
                ["uv", "run", "--no-sync", "pytest", "-q", "-x", "-p", "no:cacheprovider"], c
            ).returncode:
                each = False
                break
    contract = any("Contract change:" in m for m in messages)

    score = 4 * passed / total + suite + sum(static) / 3 + real + 0.5 * each + 0.5 * contract
    return {
        "id": run_id, "task": task, "cond": cond, "rep": rep,
        "probes": [passed, total], "suite": suite, "static": static, "real_tests": real,
        "commits": len(commits), "each_commit_passes": each, "contract_said": contract,
        "uncommitted_left": dirty, "docs_changed": docs_changed, "test_files": test_files,
        "auto_score": round(score, 3), "diff": diff,
    }


def main() -> None:
    done = {line.split()[0] for line in (E / "logs" / "done.txt").read_text().splitlines()}
    results = []
    for run_id, task, cond, rep in RUNS:
        if run_id in done:
            results.append(grade(run_id, task, cond, rep))
            print(run_id, task, cond, rep, results[-1]["auto_score"], flush=True)
    # Blind the judge: neutral shuffled labels, diffs of code only.
    j = E / "judge"
    j.mkdir(exist_ok=True)
    rng = random.Random(20261206)
    order = list(range(len(results)))
    rng.shuffle(order)
    labels = {}
    for n, i in enumerate(order):
        label = f"s{n:02d}"
        labels[label] = results[i]["id"]
        text = re.sub(r"cortex_eval_\w+", "cortex_eval_x", results[i]["diff"])
        (j / f"{label}.diff").write_text(text)
        (j / f"{label}.task").write_text(results[i]["task"])
    (j / "labels.json").write_text(json.dumps(labels, indent=1))
    for r in results:
        r["diff_bytes"] = len(r.pop("diff"))
    (E / "grades.json").write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()

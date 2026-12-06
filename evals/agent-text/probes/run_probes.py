#!/usr/bin/env python3
"""Usage: run_probes.py <tree> <t1|t2> [probes|guards]
Copies the probe files into <tree>/tests, runs the listed node ids (one per line in
probes.txt / guards.txt, no shell quoting needed) and exits with pytest's status."""
import pathlib, shutil, subprocess, sys

tree, task = pathlib.Path(sys.argv[1]).resolve(), sys.argv[2]
which = sys.argv[3] if len(sys.argv) > 3 else "probes"
here = pathlib.Path(__file__).resolve().parent / task
for f in here.glob("test_probe_*.py"):
    shutil.copy(f, tree / "tests" / f.name)
ids = [l for l in (here / f"{which}.txt").read_text().split("\n") if l]
sys.exit(subprocess.call(
    ["uv", "run", "--no-sync", "pytest", "-q", "-p", "no:cacheprovider", *ids], cwd=tree))

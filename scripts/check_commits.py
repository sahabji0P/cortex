"""Check the commits of a branch: `python scripts/check_commits.py BASE [HEAD]`.

- A commit that changes the contract (`tests/contract.json`) says "Contract change:".
- No commit changes code (`app/`, `scripts/`) and docs (`*.md`) at once.
- With `--pr-body FILE`: if the branch changes the contract, the pull request says
  "Contract change:" and links the app's pull request (`cortex-desktop#N` or its URL).
- With `--each-passes`, every commit passes `ruff check` and `pytest` by itself.

It uses only git and the standard library, so CI can run it before anything is installed.
"""

import re
import subprocess
import sys
from pathlib import Path

_CONTRACT = "tests/contract.json"
_APP_PR = re.compile(r"cortex-desktop(?:#|/pull/)\d+")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def main(argv: list[str]) -> int:
    each_passes = "--each-passes" in argv
    body_at = argv.index("--pr-body") if "--pr-body" in argv else None
    body = Path(argv[body_at + 1]).read_text() if body_at is not None else None
    if body_at is not None:
        argv = argv[:body_at] + argv[body_at + 2 :]
    refs = [arg for arg in argv if not arg.startswith("--")]
    if not 1 <= len(refs) <= 2:
        print(__doc__)
        return 2
    base, head = refs[0], refs[1] if len(refs) == 2 else "HEAD"
    commits = _git("rev-list", "--reverse", "--no-merges", f"{base}..{head}").split()
    wrong: list[str] = []
    for commit in commits:
        title = _git("log", "-1", "--format=%h %s", commit).strip()
        # Only a change: the commit that first writes the file pins what was already there.
        changed = _git(
            "diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-filter=M", commit
        )
        message = _git("log", "-1", "--format=%B", commit)
        if _CONTRACT in changed.split() and "Contract change:" not in message:
            wrong.append(f"{title}: changes the contract but does not say 'Contract change:'")
        files = _git("diff-tree", "--no-commit-id", "--name-only", "-r", commit).split()
        code = any(f.startswith(("app/", "scripts/")) for f in files)
        if code and any(f.endswith(".md") for f in files):
            wrong.append(
                f"{title}: changes code and docs at once: put the docs in a commit of their own"
            )
    contract_changed = _CONTRACT in _git("diff", "--name-only", f"{base}...{head}").split()
    if (
        body is not None
        and contract_changed
        and not ("Contract change:" in body and _APP_PR.search(body))
    ):
        wrong.append(
            "the branch changes the contract: the pull request must say 'Contract change:' "
            "and link the app's pull request that follows it (cortex-desktop#N)"
        )
    if each_passes and commits:
        start = _git("rev-parse", "--abbrev-ref", "HEAD").strip()
        start = _git("rev-parse", "HEAD").strip() if start == "HEAD" else start
        try:
            for commit in commits:
                _git("checkout", "-q", commit)
                for check in (["ruff", "check", "app", "tests"], ["pytest", "-q", "-x"]):
                    run = subprocess.run(
                        ["uv", "run", "--no-sync", *check], capture_output=True, check=False
                    )
                    if run.returncode:
                        title = _git("log", "-1", "--format=%h %s", commit).strip()
                        wrong.append(f"{title}: `{' '.join(check)}` fails")
                        break
        finally:
            _git("checkout", "-q", start)
    for line in wrong:
        print(line)
    print(f"{len(commits)} commits checked, {len(wrong)} wrong")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

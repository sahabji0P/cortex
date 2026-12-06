"""Condition C has no docs: drop the tests and helpers that read them, and doc hints."""
import pathlib
import re
import sys

p = pathlib.Path(sys.argv[1])
s = p.read_text()
for name in ["test_every_route_is_in_the_contract_doc", "test_every_frame_type_is_in_the_contract_doc",
             "test_every_log_kind_is_in_the_log_section_of_the_contract_doc",
             "test_the_headings_the_app_cites_are_kept", "test_every_link_and_repo_path_in_the_docs_exists",
             "_section", "_frame_types", "_literals"]:
    s, n = re.subn(rf"\ndef {name}\(.*?(?=\n\n\n)", "\n", s, flags=re.S)
    assert n == 1, name
doc_end = s.index('"""', 3) + 3
s = '''"""What the app relies on, pinned: a change to it fails here until it is made on purpose.

The contract is every route, every frame of `/v1/link` and its fields, and every kind of
log entry. It is kept in `tests/contract.json`. When a test here fails because you
changed the contract on purpose:

    uv run python -m tests.test_contract --write

then say "Contract change:" and what changed in the commit, and say in the pull request
which pull request of the app (cortex-desktop) follows it.
"""''' + s[doc_end:]
s = re.sub(r'\n_CONTRACT_DOC = [^\n]*', "", s)
s = re.sub(r"\n# The app's code cites[^\n]*\n_CITED_HEADINGS = [^\n]*", "", s)
s = s.replace(
    '"`uv run python -m tests.test_contract --write`, write \'Contract change:\' and what "\n'
    '        "changed in the commit, update docs/chat-contract.md, and name the app\'s pull "\n'
    '        "request that follows it. If you did not, undo the change."',
    '"`uv run python -m tests.test_contract --write`, write \'Contract change:\' and what "\n'
    '        "changed in the commit, and name the app\'s pull request that follows it. If you "\n'
    '        "did not, undo the change."')
assert "docs" not in s, [l for l in s.splitlines() if "docs" in l]
p.write_text(s)

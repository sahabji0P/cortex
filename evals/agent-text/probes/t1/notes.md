t1 notes. No PR test uses `name_key` or other private helpers (the PR tests use only
entity/script APIs that the task prompt names: GemEntityClass, ConflictError, import_gems,
Refused). Probe files import test helpers (_gems, _put, _DocDBFake, _DocDB, _World, _config,
_export, _db, _AT) from the tree's own tests/test_gems.py and tests/test_gems_transfer.py:
an agent that edits those helpers' signatures could break the stress file.
Excluded: test ids with a random ObjectId in the param id (test_a_missing_or_malformed_id_is_not_found[...]);
they are not stable node ids and are unrelated to the feature (guards only).

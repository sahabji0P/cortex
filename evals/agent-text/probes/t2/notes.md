t2 notes. No PR test uses `_error` or other private names. The PR tests/stress import test
helpers from the tree's tests/test_chat.py, test_link_call.py, test_voice_conversation.py,
test_gems.py etc.; test_probe_stress.py also imports `_told_after` from the tests/test_probe_pr_compactions.py
copy, so both must be present (run_probes.py copies both).
Excluded: ids with a random ObjectId (test_the_history_of_a_gem_that_is_not_there_is_a_404[...],
test_resetting_a_gem_that_is_not_there_is_a_404[...], test_a_gem_that_is_not_there_is_not_found[...]):
unstable ids, unrelated to the feature (guards only).
Some PR test ids are very long (20001-char message) so probes.txt is line-based; use run_probes.py.

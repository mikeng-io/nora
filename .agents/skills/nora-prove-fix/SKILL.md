---
name: nora-prove-fix
description: Proves a Nora code fix is guarded by manually reverting it and watching a named test go red, then restoring the fix and watching the same test go green. Load when asked to prove a code fix.
---

# nora-prove-fix

1. Start with a clean checkout of the committed fix and test. Run the named
   test through `scripts.pytest_gate` and confirm it collects and passes.
2. Revert the exact production change by hand, leaving the test intact. Read
   the diff to confirm the revert, then run the same test. Require exit 1 and
   a failure at the assertion for the reverted behaviour.
3. Restore the fix from HEAD and confirm the checkout is clean. Run the same
   test again and confirm it passes.
4. Report the named test and what you reverted. Keep temporary proof material
   outside Git.

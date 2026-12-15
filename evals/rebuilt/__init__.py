"""The canonical evaluation primitives.

The SDK-native spine (`evals/backbone.py`, `evals/scenarios.py`) imports
`domain.py`/`entry.py`/`grading.py`/`judge.py`/`rubric.py` from here. `evals.rebuilt`
composes nothing: its only route to Nora is `nora.subject.obtain`, which takes no collaborator.
"""

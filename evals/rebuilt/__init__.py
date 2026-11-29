"""The canonical evaluation primitives.

The SDK-native spine (`evals/backbone.py`, `evals/scenarios.py`) imports
`domain.py`/`entry.py`/`grading.py`/`judge.py`/`rubric.py` from here. The
journey modules describe the live-clock corpus's declared world and evidence.

`evals.rebuilt` composes nothing. Its only route to Nora is
`nora.subject.obtain`, and there is no way to hand that function a
collaborator.
"""

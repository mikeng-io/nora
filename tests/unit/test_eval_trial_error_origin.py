"""A trial that fails under a live gateway names where it failed, never what the error said."""

from evals.runner import _origin


def _connect() -> None:
    raise ConnectionError("prompt text that must not reach the log")


def test_a_failed_trial_names_its_origin_without_the_message() -> None:
    try:
        _connect()
    except ConnectionError as exc:
        origin = _origin(exc)

    assert origin.startswith("builtins.ConnectionError at ")
    assert origin.endswith(f"{__file__}:{_connect.__code__.co_firstlineno + 1}")
    assert "prompt text" not in origin

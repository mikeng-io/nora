"""Private recordings keep corpus and exact sampled draw identities separate."""

import json

import pytest

from evals.services import load_services


@pytest.mark.parametrize("damage", [None, "version", "empty", "names", "recording"])
def test_service_manifest_keeps_full_draw_names_and_rejects_bad_inputs(tmp_path, damage):
    recording = {"version": 1, "bindings": {"llm.base_url": "model"},
                 "services": {"model": []}}
    data = {"version": 1, "corpora": {"one": {"generated#1": recording},
                                     "two": {"generated#1": recording}}}
    if damage == "version":
        data["version"] = True
    elif damage == "empty":
        data["corpora"] = {}
    elif damage == "names":
        data["corpora"]["one"] = {"": recording}
    elif damage == "recording":
        recording["services"] = {}
    path = tmp_path / "services.json"
    path.write_text(json.dumps(data))
    if damage:
        with pytest.raises(ValueError):
            load_services(path)
    else:
        inputs = load_services(path)
        cases = inputs.corpora
        assert list(cases) == ["one", "two"]
        assert list(cases["one"]) == ["generated#1"]
        assert "generated" not in cases["one"]
        assert cases["one"]["generated#1"] is not cases["two"]["generated#1"]
        original = path.read_bytes()
        path.write_text("changed after load")
        recorded, files = [], {}
        from types import SimpleNamespace

        inputs.record(SimpleNamespace(
            retain=lambda name, data: files.__setitem__(name, data),
            record=lambda kind, **data: recorded.append((kind, data))))
        assert files["external-services.json"] == original
        import hashlib

        assert recorded[0][1]["sha256"] == hashlib.sha256(original).hexdigest()


def test_an_explicit_recorded_kind_stays_the_positional_recording(tmp_path):
    recording = {"kind": "recorded", "version": 1,
                 "bindings": {"llm.base_url": "model"}, "services": {"model": []}}
    path = tmp_path / "services.json"
    path.write_text(json.dumps(
        {"version": 1, "corpora": {"one": {"generated#1": recording}}}))
    from nora.subject.recorded_services import RecordedServices

    plan = load_services(path).corpora["one"]["generated#1"]
    assert isinstance(plan, RecordedServices)


def test_a_kind_nobody_declared_is_refused(tmp_path):
    path = tmp_path / "services.json"
    path.write_text(json.dumps({"version": 1, "corpora": {"one": {"generated#1": {
        "kind": "a_kind_nobody_declared", "version": 1, "bindings": {}, "services": {}}}}}))
    with pytest.raises(ValueError, match="unknown service kind"):
        load_services(path)


def _world_entry(endpoints=None, bindings=None):
    return {
        "kind": "world",
        "bindings": bindings or {"platforms.signal.base_url": "bridge"},
        "endpoints": endpoints or {"bridge": [
            {"method": "GET", "path": "/v1/contract",
             "response": {"status": 200, "json": {"primary": "+85290000001"}}},
        ]},
    }


def test_a_world_plan_validates(tmp_path):
    valid = _world_entry()
    malformed = [
        {**valid, "bindings": {}},
        {**valid, "endpoints": {}},
        {**valid, "bindings": {"llm.base_url": "bridge"}},
        {**valid, "bindings": {"providers.judge.base_url": "bridge"}},
        {**valid, "bindings": {"platforms.signal.base_url": "missing"}},
        _world_entry(endpoints={"bridge": [], "extra": []}),
        _world_entry(endpoints={"bridge": [{"method": "get", "path": "/v1/contract",
                                            "response": {"status": 200}}]}),
        _world_entry(endpoints={"bridge": [{"method": "GET", "path": "v1/self",
                                            "response": {"status": 200}}]}),
        _world_entry(endpoints={"bridge": [{"method": "GET", "path": "/v1/contract",
                                            "response": {"status": 199}}]}),
        _world_entry(endpoints={"bridge": [{"method": "GET", "path": "/v1/contract",
                                            "response": {"status": 200, "json": {},
                                                         "chunks": []}}]}),
        _world_entry(endpoints={"bridge": [{"method": "GET", "path": "/v1/contract",
                                            "response": {"status": 200},
                                            "unavailable": "both"}]}),
        _world_entry(endpoints={"bridge": [{"method": "GET", "path": "/v1/contract"}]}),
        _world_entry(endpoints={"bridge": [{"method": "GET", "path": "/v1/contract",
                                            "unavailable": ""}]}),
        _world_entry(endpoints={"bridge": [{"method": "GET", "path": "/v1/contract",
                                            "match": "op", "response": {"status": 200}}]}),
    ]
    for number, plan in enumerate([valid, *malformed]):
        path = tmp_path / f"services-{number}.json"
        path.write_text(json.dumps(
            {"version": 1, "corpora": {"one": {"generated#1": plan}}}))
        if number:
            with pytest.raises(ValueError):
                load_services(path)
        else:
            from nora.subject.case_world import CaseWorld

            loaded = load_services(path).corpora["one"]["generated#1"]
            assert isinstance(loaded, CaseWorld)
            assert loaded.bindings == {"platforms.signal.base_url": "bridge"}

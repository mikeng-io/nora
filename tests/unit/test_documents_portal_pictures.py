"""Which pictures of a portal room may go into a document, which others open."""

from __future__ import annotations

from tests.unit.test_documents_service import (
    DRAWING,
    PHOTO,
    _doc,
    _image,
    _object,
    _publish,
    _service,
)


async def test_a_photo_sent_in_the_portal_stays_out_and_what_nora_made_there_goes_in() -> None:
    portal = ("portal", "ken")
    here = {"platform": "portal", "conversation_id": "ken"}
    svc, store = _service(rooms={"ken": [[PHOTO]]}, objs=(
        _object(PHOTO, source="inbound", provenance=here),
        _object(DRAWING, source="generated", provenance=here)))
    refused = await _publish(svc, _doc(_image("a3f2c1")), room=portal)
    assert [f.rule for f in refused.findings] == ["media_unknown"]
    result = await _publish(svc, _doc(_image("9b8c7d")), room=portal)
    assert result.status == "ok", result
    assert (await store.get(document_id=result.document_id)).media == (DRAWING,)

package bridge

import (
	"encoding/json"
	"testing"
)

// Tagging everyone arrives as one THREAD-range mention (its fbid is the chat's
// id) beside one zero-length PROFILE mention per member. These tests pin what
// the bridge says of it on the wire and in the queued receipt.

var everyoneKey = []byte("0123456789abcdef0123456789abcdef")

func everyoneEvent(mentions []any) map[string]any {
	return map[string]any{
		"kind": "message", "room_id": "room-1", "is_group": true,
		"message_id": "mid-1", "text": "@everyone hi",
		"timestamp_ms": float64(1730300000000),
		"sender":       map[string]any{"fbid": "fb-9", "username": "bob"},
		"mentions":     mentions,
	}
}

func theRecordedShape() []any {
	return []any{
		map[string]any{"fbid": "room-1", "range_type": "THREAD", "offset": 0, "length": 9},
		map[string]any{"fbid": "fb-1", "range_type": "PROFILE", "offset": 0, "length": 0},
	}
}

func normalizeEveryone(t *testing.T, mentions []any) map[string]any {
	t.Helper()
	n, err := Normalize(everyoneEvent(mentions), "acct", everyoneKey, 1, 1730300001000)
	if err != nil || n == nil {
		t.Fatalf("normalize = %v/%v", n, err)
	}
	return n.Env.Message
}

func TestTheThreadRangeIsTagsEveryoneOnTheWire(t *testing.T) {
	msg := normalizeEveryone(t, theRecordedShape())
	if msg["tags_everyone"] != true {
		t.Fatalf("tags_everyone = %v, want true", msg["tags_everyone"])
	}
	// The chat id stays out of the people: her own id is absent and nobody is faked.
	men, _ := json.Marshal(msg["mentions"])
	if string(men) != `["fb-1"]` {
		t.Fatalf("mentions = %s, want [fb-1]", men)
	}
}

func TestAOnePersonTagOrPlainWordsDoNotTagEveryone(t *testing.T) {
	oneTag := []any{map[string]any{"fbid": "fb-1", "range_type": "PROFILE", "offset": 0, "length": 15}}
	for name, mentions := range map[string][]any{"one person": oneTag, "no range type": {map[string]any{"fbid": "fb-1", "offset": 0, "length": 6}}, "none": {}} {
		if got := normalizeEveryone(t, mentions)["tags_everyone"]; got != false {
			t.Errorf("%s: tags_everyone = %v, want false", name, got)
		}
	}
}

func TestAnEditDeltaClaimsNoTag(t *testing.T) {
	n, err := Normalize(map[string]any{
		"kind": "edit", "room_id": "room-1", "message_id": "mid-1", "text": "fixed",
		"timestamp_ms": float64(1730300005000),
	}, "acct", everyoneKey, 1, 1730300006000)
	if err != nil || n == nil {
		t.Fatalf("normalize = %v/%v", n, err)
	}
	if v, present := n.Env.Message["tags_everyone"]; present && v != false {
		t.Fatalf("an edit delta carries no mentions, so it claims no tag; got %v", v)
	}
}

func TestTheQueuedReceiptAgreesThatTaggingEveryoneAddressesHer(t *testing.T) {
	proj := &Projection{SelfAliases: []string{"fb-nora"}}
	tagged := &Envelope{Message: normalizeEveryone(t, theRecordedShape())}
	if got := receiptAddressed(tagged, proj); got != "everyone" {
		t.Fatalf("tagged everyone: via = %q, want everyone", got)
	}
	untagged := &Envelope{Message: normalizeEveryone(t, []any{})}
	if got := receiptAddressed(untagged, proj); got != "" {
		t.Fatalf("same words, no THREAD range: via = %q, want none", got)
	}
}

func TestHerOwnTagKeepsItsChannelWhenEveryoneIsTaggedToo(t *testing.T) {
	proj := &Projection{SelfAliases: []string{"fb-1"}}
	tagged := &Envelope{Message: normalizeEveryone(t, theRecordedShape())}
	if got := receiptAddressed(tagged, proj); got != "mention" {
		t.Fatalf("via = %q, want mention", got)
	}
}

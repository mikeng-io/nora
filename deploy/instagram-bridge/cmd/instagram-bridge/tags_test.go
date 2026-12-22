package main

// Who posts and story frames tag and mention, over HTTP and at /metrics. The
// handles are invented.

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/gateway/instameow/fakeig"
	"instagram-bridge/internal/session"
	"instagram-bridge/internal/stream"
	httptransport "instagram-bridge/internal/transport/http"
)

type tagKeys struct {
	Tagged         []string `json:"tagged"`
	TaggedKnown    *bool    `json:"tagged_known"`
	Mentioned      []string `json:"mentioned"`
	MentionedKnown *bool    `json:"mentioned_known"`
}

func tagsIn(t *testing.T, rec *httptest.ResponseRecorder) []tagKeys {
	t.Helper()
	if rec.Code != http.StatusOK {
		t.Fatalf("read answered %d: %s", rec.Code, rec.Body.String())
	}
	var body struct {
		Items []tagKeys `json:"items"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatalf("body did not decode: %v", err)
	}
	return body.Items
}

func sameTags(t *testing.T, what string, got []string, known *bool, wantKnown bool, want ...string) {
	t.Helper()
	if got == nil || known == nil || *known != wantKnown || !slices.Equal(got, want) {
		t.Errorf("%s = %v known %v, want %v known %v, both present", what, got, known, want, wantKnown)
	}
}

func TestItemsAndStoryFramesSayWhoTheyTagAndMention(t *testing.T) {
	f := &fakeIG{TimelineBody: []byte(fakeig.TimelineFirstPageJSON)}
	b := newTestBridge(t, f)

	items := tagsIn(t, getItems(t, b, fakeig.TimelineOwnerIGID, ""))
	sameTags(t, "reel", items[0].Tagged, items[0].TaggedKnown, true)
	// The third child carries no field, so the carousel's list stands but is
	// built from the two that did, one person once.
	sameTags(t, "carousel", items[1].Tagged, items[1].TaggedKnown, true, "synth.tagged", "synth_other")
	sameTags(t, "post with no field", items[2].Tagged, items[2].TaggedKnown, false)

	frames := tagsIn(t, getStory(t, b, fakeig.StoryIGID))
	sameTags(t, "frame tagged", frames[0].Tagged, frames[0].TaggedKnown, true, "synth.tagged")
	sameTags(t, "frame mentioned", frames[0].Mentioned, frames[0].MentionedKnown, true, "synth_mentioned")
	sameTags(t, "bare frame tagged", frames[1].Tagged, frames[1].TaggedKnown, false)
	sameTags(t, "bare frame mentioned", frames[1].Mentioned, frames[1].MentionedKnown, false)
}

func TestAMalformedTagFieldNeverRefusesThePageOrTheStory(t *testing.T) {
	page := strings.Replace(fakeig.TimelineFirstPageJSON, `"usertags": {"in": []}`, `"usertags": "x"`, 1)
	story := strings.Replace(fakeig.MeasuredStoryJSON,
		`"reel_mentions": [{"user": {"pk": "4002", "username": "synth_mentioned"}}]`, `"reel_mentions": {"a": 1}`, 1)
	if page == fakeig.TimelineFirstPageJSON || story == fakeig.MeasuredStoryJSON {
		t.Fatal("the fixtures no longer carry the fields this test rewrites")
	}
	b := newTestBridge(t, &fakeIG{TimelineBody: []byte(page), StoryBody: []byte(story)})

	items := tagsIn(t, getItems(t, b, fakeig.TimelineOwnerIGID, ""))
	if len(items) != 3 {
		t.Fatalf("got %d items, want the page's 3", len(items))
	}
	sameTags(t, "unreadable reel", items[0].Tagged, items[0].TaggedKnown, false)
	frames := tagsIn(t, getStory(t, b, fakeig.StoryIGID))
	if len(frames) != 2 {
		t.Fatalf("got %d frames, want 2", len(frames))
	}
	sameTags(t, "unreadable mention", frames[0].Mentioned, frames[0].MentionedKnown, false)
}

// The counts are how a deployment learns whether Instagram sends these fields
// at all: by state and kind, with no handle in them.
func TestTagStatesAreCountedByKindWithNoHandle(t *testing.T) {
	f := &fakeIG{TimelineBody: []byte(fakeig.TimelineFirstPageJSON)}
	hub := stream.NewHub()
	gw := gateway.NewBridge(gateway.Options{
		Store: session.Store{Dir: t.TempDir()}, State: "authenticated", Connected: true,
		Client: f, DocIssuer: f, Sink: hub,
		Docs: gateway.QueryDocs{Story: testStoryDocID, Timeline: testTimelineDocID},
	})
	metrics := bridge.NewMetrics()
	h := httptransport.New(app.New(gw, gw, gw), hub, time.Now()).
		WithV1(&httptransport.V1{Metrics: metrics}).Routes()
	b := &testBridge{gw: gw, hub: hub, h: h}

	tagsIn(t, getItems(t, b, fakeig.TimelineOwnerIGID, ""))
	tagsIn(t, getStory(t, b, fakeig.StoryIGID))

	text := request(t, b, http.MethodGet, "/metrics", nil).Body.String()
	for _, line := range []string{
		"nora_bridge_item_tags_reel_none 1",
		"nora_bridge_item_tags_post_some 1",
		"nora_bridge_item_tags_post_not_carried 1",
		"nora_bridge_item_tags_post_unreadable 0",
		"nora_bridge_item_tags_story_frame_some 1",
		"nora_bridge_item_tags_story_frame_not_carried 1",
		"nora_bridge_item_mentions_story_frame_some 1",
		"nora_bridge_item_mentions_story_frame_not_carried 1",
	} {
		if !strings.Contains(text, line+"\n") {
			t.Errorf("/metrics is missing %q:\n%s", line, text)
		}
	}
	if strings.Contains(text, "synth") {
		t.Errorf("/metrics carries a handle:\n%s", text)
	}
}

package main

// The like of one story frame, over the same wired bridge and fake as a post's (social_write_test.go).

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"instagram-bridge/internal/domain"
	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/gateway/instameow/fakeig"
)

const storyTarget = "story:1001_" + fakeig.StoryIGID

func likeStory(b *testBridge) *httptest.ResponseRecorder { return act(b, "media_like", storyTarget) }

func storyState(b *testBridge) *httptest.ResponseRecorder {
	return social(b, http.MethodGet, "/social/state?account=primary&canonical_target_id="+storyTarget, "")
}

// showing is the fake with this answer to the story read.
func showing(a fakeig.RESTAnswer) *fakeig.Likes {
	likes := &fakeig.Likes{}
	likes.Story(a)
	return likes
}

// captioned is the story with this caption, and with a frame no read can take.
func captioned(words string) string {
	return strings.Replace(fakeig.MeasuredStoryJSON,
		`"caption": {"text": "synthetic story caption"}`, `"taken_at": "x", "caption": {"text": `+words+`}`, 1)
}

func storyLiked() string {
	return strings.Replace(fakeig.MeasuredStoryJSON, `"has_liked": false`, `"has_liked": true`, 1)
}

// sent is the like documents that reached Instagram, without the story reads before them.
func sent(likes *fakeig.Likes) []fakeig.DocRequest {
	var out []fakeig.DocRequest
	for _, call := range likes.Calls() {
		if call.FriendlyName != fakeig.StoryDocument {
			out = append(out, call)
		}
	}
	return out
}

func TestAStoryIsLookedAtAndThenLikedOnceByItsOwnDocument(t *testing.T) {
	for operation, tc := range map[string]struct{ story, document, docID string }{
		"media_like":   {fakeig.MeasuredStoryJSON, fakeig.StoryLikeDocument, testStoryLikeDocID},
		"media_unlike": {storyLiked(), fakeig.StoryUnlikeDocument, testStoryUnlikeDocID},
	} {
		likes := showing(fakeig.RESTAnswer{Body: tc.story})
		b := newTestBridge(t, &fakeIG{}, withLikes(likes))
		if rec := act(b, operation, storyTarget); rec.Code != http.StatusOK || strings.TrimSpace(rec.Body.String()) != `{"ok":true}` {
			t.Fatalf("%s answered %d: %s", operation, rec.Code, rec.Body.String())
		}
		want := fakeig.DocRequest{
			Endpoint: "https://www.instagram.com/api/graphql", FriendlyName: tc.document, DocID: tc.docID,
			Referer:   "https://www.instagram.com/stories/nka_bpumvg/1001/",
			Variables: `{"input":{"media_id":"1001","actor_id":"18247361241432477","client_mutation_id":"1"}}`,
		}
		calls := likes.Calls()
		if len(calls) != 2 || calls[0].FriendlyName != fakeig.StoryDocument || calls[1] != want {
			t.Errorf("%s sent %+v, want the read and then %+v", operation, calls, want)
		}
	}
}

func TestAStoryThatAlreadyIsAsAskedIsNotTouched(t *testing.T) {
	likes := showing(fakeig.RESTAnswer{Body: storyLiked()})
	if rec := likeStory(newTestBridge(t, &fakeIG{}, withLikes(likes))); rec.Code != http.StatusOK || len(sent(likes)) != 0 {
		t.Errorf("answered %d after %+v", rec.Code, sent(likes))
	}
}

// What the look at the story says before a like, and that nothing is then sent. The state read
// after a like hears the same, but a lost answer is no proof there.
func TestNoLikeIsSentToAStoryThatCannotBeSeen(t *testing.T) {
	for name, tc := range map[string]struct {
		story        fakeig.RESTAnswer
		status       int
		code         string
		stateStatus  int
		stateCode    string
		stillLatched bool
	}{
		"ended":          {fakeig.RESTAnswer{Body: fakeig.NoStoryJSON}, 404, "not_found", 404, "not_found", false},
		"another frame":  {fakeig.RESTAnswer{Body: strings.ReplaceAll(fakeig.MeasuredStoryJSON, `"1001"`, `"1003"`)}, 404, "not_found", 404, "not_found", false},
		"close friends":  {fakeig.RESTAnswer{Body: strings.Replace(fakeig.MeasuredStoryJSON, `"media_type": 1,`, `"media_type": 1, "audience": "besties",`, 1)}, 404, "not_found", 404, "not_found", false},
		"another owner":  {fakeig.RESTAnswer{Body: strings.ReplaceAll(fakeig.MeasuredStoryJSON, fakeig.StoryIGID, "5")}, 503, "unavailable", 502, "uncertain", false},
		"lost":           {fakeig.RESTAnswer{Err: errors.New("connection reset")}, 503, "unavailable", 502, "uncertain", false},
		"server error":   {fakeig.RESTAnswer{Status: 500, Body: `{}`}, 503, "unavailable", 502, "uncertain", false},
		"old document":   {fakeig.RESTAnswer{Body: `{"errors":[{"message":"unknown doc_id"}]}`}, 501, "unsupported", 501, "unsupported", false},
		"429":            {fakeig.RESTAnswer{Status: 429, Body: `{}`}, 429, "http_429", 429, "http_429", true},
		"action block":   {fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required"}`}, 403, "writes_blocked", 403, "writes_blocked", true},
		"checkpoint":     {fakeig.RESTAnswer{Status: 400, Body: `{"message":"checkpoint_required"}`}, 409, "needs_human", 409, "needs_human", true},
		"block in error": {fakeig.RESTAnswer{Body: `{"errors":[{"message":"no","description":"feedback_required"}]}`}, 403, "writes_blocked", 403, "writes_blocked", true},
		// Somebody's own words in a story that cannot be read, or one that breaks off.
		"words in a caption":  {fakeig.RESTAnswer{Body: captioned(`"feedback_required sentry_block"`)}, 503, "unavailable", 502, "uncertain", false},
		"words, then the end": {fakeig.RESTAnswer{Body: captioned(`"feedback_required sentry_block"`)[:900]}, 503, "unavailable", 502, "uncertain", false},
	} {
		t.Run(name, func(t *testing.T) {
			likes := showing(tc.story)
			b := newTestBridge(t, &fakeIG{}, withLikes(likes))
			rec := likeStory(b)
			wantFailure(t, rec, tc.status, tc.code)
			if calls := sent(likes); len(calls) != 0 {
				t.Errorf("sent %+v", calls)
			}
			if strings.Contains(rec.Body.String(), fakeig.StoryIGID) {
				t.Errorf("the answer names the account: %s", rec.Body.String())
			}
			wantFailure(t, storyState(newTestBridge(t, &fakeIG{}, withLikes(showing(tc.story)))), tc.stateStatus, tc.stateCode)

			likes.Story(fakeig.RESTAnswer{Body: fakeig.MeasuredStoryJSON})
			if ok := likeStory(b).Code == http.StatusOK; ok == tc.stillLatched {
				t.Errorf("the next like was taken: %t", ok)
			}
		})
	}
}

func TestOnlyAClearYesIsALikeOfAStory(t *testing.T) {
	said := func(status string) fakeig.RESTAnswer {
		return fakeig.RESTAnswer{Body: `{"data":{"xig_send_story_like":` + status + `}}`}
	}
	for name, tc := range map[string]struct {
		answer fakeig.RESTAnswer
		status int
		code   string
		state  domain.SessionState
	}{
		"said no":          {said(`{"status":false}`), 502, "uncertain", domain.StateAuthenticated},
		"without a word":   {said(`{"status":null}`), 502, "uncertain", domain.StateAuthenticated},
		"another word":     {said(`{"status":"ok"}`), 502, "uncertain", domain.StateAuthenticated},
		"no result":        {said(`null`), 502, "uncertain", domain.StateAuthenticated},
		"an unlike's word": {fakeig.RESTAnswer{Body: fakeig.StoryUnlikedJSON}, 502, "uncertain", domain.StateAuthenticated},
		"lost":             {fakeig.RESTAnswer{Err: errors.New("connection reset")}, 502, "uncertain", domain.StateAuthenticated},
		"refused":          {fakeig.RESTAnswer{Status: 400, Body: `{"status":"fail"}`}, 422, "refused", domain.StateAuthenticated},
		"429":              {fakeig.RESTAnswer{Status: 429}, 429, "http_429", domain.StateAuthenticated},
		"checkpoint":       {fakeig.RESTAnswer{Status: 400, Body: `{"message":"checkpoint_required"}`}, 409, "needs_human", domain.StateCheckpointed},
	} {
		t.Run(name, func(t *testing.T) {
			likes := likesAnswering(tc.answer)
			b := newTestBridge(t, &fakeIG{}, withLikes(likes))
			wantFailure(t, likeStory(b), tc.status, tc.code)
			if n, state := len(sent(likes)), b.gw.Snapshot().State; n != 1 || state != tc.state {
				t.Errorf("sent %d, session %q; want 1 and %q", n, state, tc.state)
			}
		})
	}
}

func TestAStoryIsNotLikedWithoutItsOwnDocuments(t *testing.T) {
	for name, docs := range map[string]gateway.QueryDocs{
		"only a post's":    {Story: "1", Like: testLikeDocID, Unlike: testUnlikeDocID},
		"no story read":    {StoryLike: testStoryLikeDocID},
		"that of a post":   {Story: "1", Like: "2", StoryLike: "2"},
		"that of its undo": {Story: "1", StoryLike: "2", StoryUnlike: "2"},
	} {
		t.Run(name, func(t *testing.T) {
			likes := &fakeig.Likes{}
			wantFailure(t, likeStory(newTestBridge(t, &fakeIG{}, withLikes(likes), withDocs(docs))), http.StatusNotImplemented, "unsupported")
			if n := len(likes.Calls()); n != 0 {
				t.Fatalf("%d requests reached Instagram", n)
			}
		})
	}
}

func TestTheStateOfAStoryIsWhatItsReadSays(t *testing.T) {
	for body, want := range map[string]string{storyLiked(): `{"liked":true}`, fakeig.MeasuredStoryJSON: `{"liked":false}`} {
		likes := showing(fakeig.RESTAnswer{Body: body})
		if rec := storyState(newTestBridge(t, &fakeIG{}, withLikes(likes))); strings.TrimSpace(rec.Body.String()) != want {
			t.Errorf("answered %d %s, want %s", rec.Code, rec.Body.String(), want)
		}
	}
	silent := strings.Replace(fakeig.MeasuredStoryJSON, `"has_liked": false,`, "", 1)
	wantFailure(t, storyState(newTestBridge(t, &fakeIG{}, withLikes(showing(fakeig.RESTAnswer{Body: silent})))), http.StatusBadGateway, "uncertain")
}

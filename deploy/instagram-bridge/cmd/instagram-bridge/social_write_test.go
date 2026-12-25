package main

// The like, end to end over the wired bridge, a fake that takes likes and a raw-REST fake for the
// state read. Both record every request.

import (
	"bytes"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/domain"
	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/gateway/instameow/fakeig"
)

const (
	mediaInfoURL    = "https://www.instagram.com/api/v1/media/"
	testLikeDocID   = "91"
	testUnlikeDocID = "92"

	testStoryLikeDocID   = "93"
	testStoryUnlikeDocID = "94"
)

// withLikes sends the bridge's likes to this fake, under obviously fake doc_ids.
func withLikes(likes *fakeig.Likes) bridgeOpt {
	return func(o *gateway.Options) {
		o.DocIssuer, o.Docs.Like, o.Docs.Unlike = likes, testLikeDocID, testUnlikeDocID
		o.Docs.StoryLike, o.Docs.StoryUnlike = testStoryLikeDocID, testStoryUnlikeDocID
	}
}

// likesAnswering is the fake with one answer to every like and unlike.
func likesAnswering(a fakeig.RESTAnswer) *fakeig.Likes {
	likes := &fakeig.Likes{}
	likes.Answer(a)
	return likes
}

// likedREST says that the carousel post is liked.
func likedREST() *fakeig.REST {
	rest := fakeig.NewREST()
	rest.Answer("GET "+mediaInfoURL, fakeig.RESTAnswer{Body: likedJSON(fakeig.CarouselMediaID, "true")})
	return rest
}

func likedJSON(pk, liked string) string {
	return `{"items":[{"pk":"` + pk + `","has_liked":` + liked + `}],"status":"ok"}`
}

func social(b *testBridge, method, path, body string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	b.social.ServeHTTP(rec, httptest.NewRequest(method, path, strings.NewReader(body)))
	return rec
}

func act(b *testBridge, operation, target string) *httptest.ResponseRecorder {
	body, _ := json.Marshal(map[string]string{
		"account": "primary", "operation": operation, "canonical_target_id": target,
	})
	return social(b, http.MethodPost, "/social/actions", string(body))
}

func likeOf(b *testBridge) *httptest.ResponseRecorder {
	return act(b, "media_like", "post:"+fakeig.CarouselShortcode)
}

func stateOf(b *testBridge) *httptest.ResponseRecorder {
	return social(b, http.MethodGet, "/social/state?account=primary&canonical_target_id=post:"+fakeig.CarouselShortcode, "")
}

func wantFailure(t *testing.T, rec *httptest.ResponseRecorder, status int, code string) {
	t.Helper()
	if got := decodeEnvelope(t, rec).Error.Code; rec.Code != status || got != code {
		t.Fatalf("answered %d %q, want %d %q", rec.Code, got, status, code)
	}
}

func TestALikeAndAnUnlikeAreEachSentOnceForTheirOwnPost(t *testing.T) {
	likes := &fakeig.Likes{}
	b := newTestBridge(t, &fakeIG{}, withLikes(likes))
	page := "https://www.instagram.com/p/" + fakeig.CarouselShortcode + "/"
	own := `"media_id":"` + fakeig.CarouselMediaID + `","actor_id":"18247361241432477","client_mutation_id":"1"}}`
	for operation, want := range map[string]fakeig.DocRequest{
		"media_like": {FriendlyName: fakeig.LikeDocument, DocID: testLikeDocID,
			Variables: `{"include_hidden_likes_string_variant":false,"input":{"container_module":"single_post",` + own},
		"media_unlike": {FriendlyName: fakeig.UnlikeDocument, DocID: testUnlikeDocID,
			Variables: `{"include_hidden_likes_string_variant":false,"input":{` + own},
	} {
		want.Endpoint, want.Referer = "https://www.instagram.com/api/graphql", page
		before := len(likes.Calls())
		rec := act(b, operation, "post:"+fakeig.CarouselShortcode)
		if rec.Code != http.StatusOK || strings.TrimSpace(rec.Body.String()) != `{"ok":true}` {
			t.Fatalf("%s answered %d: %s", operation, rec.Code, rec.Body.String())
		}
		if calls := likes.Calls()[before:]; len(calls) != 1 || calls[0] != want {
			t.Errorf("%s sent %+v, want one %+v", operation, calls, want)
		}
	}
}

func TestALikeWithoutItsOwnDocumentIsNotSent(t *testing.T) {
	for name, docs := range map[string]gateway.QueryDocs{
		"none":             {},
		"only an unlike":   {Unlike: testUnlikeDocID},
		"that of a read":   {Story: "1", Like: "1", Unlike: testUnlikeDocID},
		"that of its undo": {Like: "1", Unlike: "1"},
	} {
		t.Run(name, func(t *testing.T) {
			likes := &fakeig.Likes{}
			b := newTestBridge(t, &fakeIG{}, withLikes(likes), withDocs(docs))
			wantFailure(t, likeOf(b), http.StatusNotImplemented, "unsupported")
			if n := len(likes.Calls()); n != 0 {
				t.Fatalf("%d requests reached Instagram", n)
			}
		})
	}
}

func TestEverythingButALikeIsRefusedWithoutARequest(t *testing.T) {
	likes, rest := &fakeig.Likes{}, likedREST()
	b := newTestBridge(t, &fakeIG{}, withLikes(likes), withREST(rest))
	post := "post:" + fakeig.CarouselShortcode
	for _, operation := range []string{
		"media_save", "media_unsave", "user_follow", "user_unfollow", "request_approve",
		"request_reject", "comment", "post", "like", "",
	} {
		wantFailure(t, act(b, operation, post), http.StatusNotImplemented, "unsupported")
	}
	wantFailure(t, social(b, http.MethodGet, "/social/state?canonical_target_id=account:1001", ""),
		http.StatusNotImplemented, "unsupported")
	// The slug of a private account's post is longer, and no media id can be read from it.
	wantFailure(t, act(b, "media_like", "post:"+strings.Repeat("A", 39)), http.StatusNotImplemented, "unsupported")
	for _, target := range []string{"", "post:", fakeig.CarouselShortcode, "account:1001", "post:a/b", "post:A",
		"story:", "story:1001", "story:1001_", "story:01001_" + fakeig.StoryIGID, "1001_" + fakeig.StoryIGID,
		"story:" + strings.Repeat("9", 20) + "_1"} {
		wantFailure(t, act(b, "media_like", target), http.StatusBadRequest, "invalid_target")
	}
	if n := len(rest.Calls()) + len(likes.Calls()); n != 0 {
		t.Fatalf("%d requests reached Instagram", n)
	}
	if rec := likeOf(b); rec.Code != http.StatusOK || len(likes.Calls()) != 1 {
		t.Fatalf("the control like answered %d", rec.Code)
	}
}

// What Instagram may say to a like or to the state read, and what the write bridge must hear.
func TestPushbackIsNamedSoThatTheWriteBridgeHalts(t *testing.T) {
	for name, tc := range map[string]struct {
		answer fakeig.RESTAnswer
		status int
		code   string
		state  domain.SessionState
	}{
		"checkpoint":     {fakeig.RESTAnswer{Status: 400, Body: `{"message":"checkpoint_required","status":"fail"}`}, 409, "needs_human", domain.StateCheckpointed},
		"challenge":      {fakeig.RESTAnswer{Status: 400, Body: `{"message":"challenge_required"}`}, 409, "needs_human", domain.StateCheckpointed},
		"login":          {fakeig.RESTAnswer{Status: 403, Body: `{"message":"login_required"}`}, 409, "needs_human", domain.StateLoggedOut},
		"checkpoint 200": {fakeig.RESTAnswer{Body: `{"message":"checkpoint_required","status":"fail"}`}, 409, "needs_human", domain.StateCheckpointed},
		"429":            {fakeig.RESTAnswer{Status: 429}, 429, "http_429", domain.StateAuthenticated},
		"action block":   {fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required","spam":true}`}, 403, "writes_blocked", domain.StateAuthenticated},
	} {
		for route, call := range map[string]func(*testBridge) *httptest.ResponseRecorder{"like": likeOf, "state": stateOf} {
			t.Run(name+" on the "+route, func(t *testing.T) {
				likes, rest := likesAnswering(tc.answer), likedREST()
				rest.Answer("GET "+mediaInfoURL, tc.answer)
				b := newTestBridge(t, &fakeIG{}, withLikes(likes), withREST(rest))
				wantFailure(t, call(b), tc.status, tc.code)
				if n := len(rest.Calls()) + len(likes.Calls()); n != 1 {
					t.Errorf("%d requests, want 1 and no retry", n)
				}
				// A checkpoint on a like is a checkpoint of the one session, messages included.
				if got := b.gw.Snapshot().State; got != tc.state {
					t.Errorf("session = %q, want %q", got, tc.state)
				}
			})
		}
	}
}

func TestOnlyAnAnswerThatProvesItSaysTheLikeDidNotHappen(t *testing.T) {
	for name, tc := range map[string]struct {
		answer fakeig.RESTAnswer
		status int
		code   string
	}{
		// About the address, and never told as a missing post.
		"unknown address":  {fakeig.RESTAnswer{Status: 404, Body: `<html>`}, 422, "refused"},
		"old document":     {fakeig.RESTAnswer{Status: 400, Body: `{"errors":[{"message":"unknown doc_id"}]}`}, 501, "unsupported"},
		"refused":          {fakeig.RESTAnswer{Status: 400, Body: `{"message":"no","status":"fail"}`}, 422, "refused"},
		"server error":     {fakeig.RESTAnswer{Status: 500, Body: `{}`}, 502, "uncertain"},
		"lost":             {fakeig.RESTAnswer{Err: errors.New("connection reset")}, 502, "uncertain"},
		"not JSON":         {fakeig.RESTAnswer{Body: `<html>`}, 502, "uncertain"},
		"old document 200": {fakeig.RESTAnswer{Body: `{"errors":[{"message":"unknown doc_id"}]}`}, 501, "unsupported"},
		"block in error":   {fakeig.RESTAnswer{Body: `{"errors":[{"message":"x","description":"feedback_required"}]}`}, 403, "writes_blocked"},
		"an error":         {fakeig.RESTAnswer{Body: `{"data":{"xig_media_like":null},"errors":[{"message":"no"}]}`}, 502, "uncertain"},
		"no root":          {fakeig.RESTAnswer{Body: `{"data":{},"status":"ok"}`}, 502, "uncertain"},
		"a page":           {fakeig.RESTAnswer{Body: `<!DOCTYPE html><html>`}, 502, "uncertain"},
		"not liked":        {fakeig.RESTAnswer{Body: `{"data":{"xig_media_like":{"media":{"has_liked":false}}}}`}, 502, "uncertain"},
		"without a word":   {fakeig.RESTAnswer{Body: `{"data":{"xig_media_like":{"media":null}}}`}, 502, "uncertain"},
	} {
		t.Run(name, func(t *testing.T) {
			wantFailure(t, likeOf(newTestBridge(t, &fakeIG{}, withLikes(likesAnswering(tc.answer)))), tc.status, tc.code)
		})
	}
}

func TestTheAnswersOwnWordOnThePostOutweighsItsComplaints(t *testing.T) {
	complaint := `"errors":[{"message":"some document field failed"}]`
	said := func(liked string) *fakeig.Likes {
		return likesAnswering(fakeig.RESTAnswer{Body: `{"data":{"xig_media_like":{"media":{"has_liked":` + liked + `}}},` + complaint + `}`})
	}
	if rec := likeOf(newTestBridge(t, &fakeIG{}, withLikes(said("true")))); rec.Code != http.StatusOK {
		t.Errorf("a like that was taken answered %d: %s", rec.Code, rec.Body.String())
	}
	wantFailure(t, likeOf(newTestBridge(t, &fakeIG{}, withLikes(said("false")))), http.StatusBadGateway, "uncertain")
}

func TestTheStateReadNeverGuesses(t *testing.T) {
	for name, tc := range map[string]struct{ body, want string }{
		"liked":        {likedJSON(fakeig.CarouselMediaID, "true"), `{"liked":true}`},
		"not liked":    {likedJSON(fakeig.CarouselMediaID, "false"), `{"liked":false}`},
		"another post": {likedJSON("42", "true"), ""},
		"no field":     {`{"items":[{"pk":"` + fakeig.CarouselMediaID + `"}],"status":"ok"}`, ""},
		"no post":      {`{"items":[],"status":"ok"}`, ""},
	} {
		t.Run(name, func(t *testing.T) {
			rest := likedREST()
			rest.Answer("GET "+mediaInfoURL, fakeig.RESTAnswer{Body: tc.body})
			rec := stateOf(newTestBridge(t, &fakeIG{}, withREST(rest)))
			if tc.want == "" {
				wantFailure(t, rec, http.StatusBadGateway, "uncertain")
			} else if got := strings.TrimSpace(rec.Body.String()); rec.Code != http.StatusOK || got != tc.want {
				t.Fatalf("answered %d %s, want %s", rec.Code, got, tc.want)
			}
		})
	}
}

// A session that is only starting is no reason for a halt a person must lift; one that Instagram
// has refused is.
func TestASessionThatCannotLikeSendsNothing(t *testing.T) {
	for name, tc := range map[string]struct {
		opt    bridgeOpt
		status int
		code   string
	}{
		"starting":     {withState(domain.StateLoggedOut, app.DetailStarting), 503, "unavailable"},
		"rebuilding":   {withNoClient(), 503, "unavailable"},
		"logged out":   {withState(domain.StateLoggedOut, "missing cookies"), 409, "needs_human"},
		"checkpointed": {withState(domain.StateCheckpointed, "challenge required"), 409, "needs_human"},
	} {
		t.Run(name, func(t *testing.T) {
			likes, rest := &fakeig.Likes{}, likedREST()
			b := newTestBridge(t, &fakeIG{}, withLikes(likes), withREST(rest), tc.opt)
			wantFailure(t, likeOf(b), tc.status, tc.code)
			wantFailure(t, stateOf(b), tc.status, tc.code)
			if n := len(rest.Calls()) + len(likes.Calls()); n != 0 {
				t.Fatalf("%d requests reached Instagram", n)
			}
		})
	}
}

func TestAnActionBlockStopsLikesAndCommentsAcrossARestart(t *testing.T) {
	dir, rest := t.TempDir(), summonsREST()
	likes := likesAnswering(fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required"}`})
	b := newTestBridgeWithComments(t, summonsIG(), writesOn(), withLikes(likes), withREST(rest), withStoreDir(dir))
	summon(t, b)
	wantFailure(t, likeOf(b), http.StatusForbidden, "writes_blocked")

	likes.Answer(fakeig.RESTAnswer{Body: fakeig.LikedJSON})
	before := len(rest.Calls()) + len(likes.Calls())
	b = newTestBridgeWithComments(t, summonsIG(), writesOn(), withLikes(likes), withREST(rest), withStoreDir(dir))
	wantFailure(t, likeOf(b), http.StatusForbidden, "writes_blocked")
	wantFailure(t, request(t, b, http.MethodPost, commentsPath(fakeig.CarouselShortcode), replyBody(fakeig.MentionCommentID, "hi")),
		http.StatusForbidden, "writes_blocked")
	if n := len(rest.Calls()) + len(likes.Calls()); n != before {
		t.Fatalf("%d requests after the block", n-before)
	}
}

func TestABlockOnTheStateReadStopsLikesAndComments(t *testing.T) {
	for name, tc := range map[string]struct {
		answer fakeig.RESTAnswer
		status int
		code   string
	}{
		"block": {fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required"}`}, http.StatusForbidden, "writes_blocked"},
		"429":   {fakeig.RESTAnswer{Status: 429, Body: `{}`}, http.StatusTooManyRequests, "http_429"},
	} {
		t.Run(name, func(t *testing.T) {
			likes, rest := &fakeig.Likes{}, summonsREST()
			rest.Answer("GET "+mediaInfoURL, tc.answer)
			b := newTestBridgeWithComments(t, summonsIG(), writesOn(), withLikes(likes), withREST(rest))
			summon(t, b)
			wantFailure(t, stateOf(b), tc.status, tc.code)

			before := len(rest.Calls()) + len(likes.Calls())
			wantFailure(t, likeOf(b), http.StatusForbidden, "writes_blocked")
			wantFailure(t, request(t, b, http.MethodPost, commentsPath(fakeig.CarouselShortcode), replyBody(fakeig.MentionCommentID, "hi")),
				http.StatusForbidden, "writes_blocked")
			if n := len(rest.Calls()) + len(likes.Calls()); n != before {
				t.Fatalf("%d requests after the block", n-before)
			}
		})
	}
}

func TestALikeLeavesNoPostInTheLogOrTheError(t *testing.T) {
	var logged bytes.Buffer
	old := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&logged, nil)))
	defer slog.SetDefault(old)
	named := fakeig.CarouselMediaID + " at /p/" + fakeig.CarouselShortcode
	out := ""
	for _, answer := range []fakeig.RESTAnswer{
		{Err: errors.New("reset, sending " + named)},
		{Body: `{"errors":[{"message":"` + named + `","summary":"` + named + `"}]}`},
	} {
		out += likeOf(newTestBridge(t, &fakeIG{}, withLikes(likesAnswering(answer)))).Body.String()
	}
	out += logged.String()
	if !strings.Contains(out, "social route failed") {
		t.Fatalf("nothing was logged: %s", out)
	}
	for _, private := range []string{fakeig.CarouselMediaID, fakeig.CarouselShortcode} {
		if strings.Contains(out, private) {
			t.Errorf("%q leaked: %s", private, out)
		}
	}
}

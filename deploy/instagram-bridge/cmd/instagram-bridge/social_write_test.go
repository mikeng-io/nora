package main

// The like, end to end over the wired bridge and a raw-REST fake that records every request.

import (
	"bytes"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/domain"
	"instagram-bridge/internal/gateway/instameow/fakeig"
)

const (
	likesURL     = "https://www.instagram.com/api/v1/web/likes/"
	mediaInfoURL = "https://www.instagram.com/api/v1/media/"
)

// likesREST accepts a like and says that the carousel post is liked.
func likesREST() *fakeig.REST {
	rest := fakeig.NewREST()
	rest.Answer("POST "+likesURL, fakeig.RESTAnswer{Body: `{"status":"ok"}`})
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
	rest := likesREST()
	b := newTestBridge(t, &fakeIG{}, withREST(rest))
	for operation, verb := range map[string]string{"media_like": "like", "media_unlike": "unlike"} {
		before := len(rest.Calls())
		rec := act(b, operation, "post:"+fakeig.CarouselShortcode)
		if rec.Code != http.StatusOK || strings.TrimSpace(rec.Body.String()) != `{"ok":true}` {
			t.Fatalf("%s answered %d: %s", operation, rec.Code, rec.Body.String())
		}
		calls := rest.Calls()[before:]
		if len(calls) != 1 {
			t.Fatalf("%s made %d requests, want 1", operation, len(calls))
		}
		c := calls[0]
		if c.Method != http.MethodPost || c.URL != likesURL+fakeig.CarouselMediaID+"/"+verb+"/" || !c.Once {
			t.Errorf("%s sent %s %s (once=%v)", operation, c.Method, c.URL, c.Once)
		}
		form, _ := url.ParseQuery(string(c.Payload))
		if form.Get("fb_dtsg") == "" || form.Get("jazoest") == "" {
			t.Errorf("%s left the web client's form tokens out: %v", operation, form)
		}
	}
}

func TestEverythingButALikeIsRefusedWithoutARequest(t *testing.T) {
	rest := likesREST()
	b := newTestBridge(t, &fakeIG{}, withREST(rest))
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
	for _, target := range []string{"", "post:", fakeig.CarouselShortcode, "account:1001", "post:a/b", "post:A"} {
		wantFailure(t, act(b, "media_like", target), http.StatusBadRequest, "invalid_target")
	}
	if n := len(rest.Calls()); n != 0 {
		t.Fatalf("%d requests reached Instagram", n)
	}
	if rec := likeOf(b); rec.Code != http.StatusOK || len(rest.Calls()) != 1 {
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
				rest := likesREST()
				rest.Answer("POST "+likesURL, tc.answer)
				rest.Answer("GET "+mediaInfoURL, tc.answer)
				b := newTestBridge(t, &fakeIG{}, withREST(rest))
				wantFailure(t, call(b), tc.status, tc.code)
				if n := len(rest.Calls()); n != 1 {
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
		"no such post":   {fakeig.RESTAnswer{Status: 404, Body: `{}`}, 404, "not_found"},
		"refused":        {fakeig.RESTAnswer{Status: 400, Body: `{"message":"no","status":"fail"}`}, 422, "refused"},
		"server error":   {fakeig.RESTAnswer{Status: 500, Body: `{}`}, 502, "uncertain"},
		"lost":           {fakeig.RESTAnswer{Err: errors.New("connection reset")}, 502, "uncertain"},
		"not JSON":       {fakeig.RESTAnswer{Body: `<html>`}, 502, "uncertain"},
		"without status": {fakeig.RESTAnswer{Body: `{}`}, 502, "uncertain"},
	} {
		t.Run(name, func(t *testing.T) {
			rest := likesREST()
			rest.Answer("POST "+likesURL, tc.answer)
			wantFailure(t, likeOf(newTestBridge(t, &fakeIG{}, withREST(rest))), tc.status, tc.code)
		})
	}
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
			rest := likesREST()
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
			rest := likesREST()
			b := newTestBridge(t, &fakeIG{}, withREST(rest), tc.opt)
			wantFailure(t, likeOf(b), tc.status, tc.code)
			wantFailure(t, stateOf(b), tc.status, tc.code)
			if n := len(rest.Calls()); n != 0 {
				t.Fatalf("%d requests reached Instagram", n)
			}
		})
	}
}

func TestAnActionBlockStopsLikesAndCommentsAcrossARestart(t *testing.T) {
	dir, rest := t.TempDir(), summonsREST()
	rest.Answer("POST "+likesURL, fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required"}`})
	b := newTestBridgeWithComments(t, summonsIG(), writesOn(), withREST(rest), withStoreDir(dir))
	summon(t, b)
	wantFailure(t, likeOf(b), http.StatusForbidden, "writes_blocked")

	rest.Answer("POST "+likesURL, fakeig.RESTAnswer{Body: `{"status":"ok"}`})
	before := len(rest.Calls())
	b = newTestBridgeWithComments(t, summonsIG(), writesOn(), withREST(rest), withStoreDir(dir))
	wantFailure(t, likeOf(b), http.StatusForbidden, "writes_blocked")
	wantFailure(t, request(t, b, http.MethodPost, commentsPath(fakeig.CarouselShortcode), replyBody(fakeig.MentionCommentID, "hi")),
		http.StatusForbidden, "writes_blocked")
	if n := len(rest.Calls()); n != before {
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
			rest := summonsREST()
			rest.Answer("GET "+mediaInfoURL, tc.answer)
			b := newTestBridgeWithComments(t, summonsIG(), writesOn(), withREST(rest))
			summon(t, b)
			wantFailure(t, stateOf(b), tc.status, tc.code)

			before := len(rest.Calls())
			wantFailure(t, likeOf(b), http.StatusForbidden, "writes_blocked")
			wantFailure(t, request(t, b, http.MethodPost, commentsPath(fakeig.CarouselShortcode), replyBody(fakeig.MentionCommentID, "hi")),
				http.StatusForbidden, "writes_blocked")
			if n := len(rest.Calls()); n != before {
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
	rest := likesREST()
	rest.Answer("POST "+likesURL, fakeig.RESTAnswer{Err: errors.New(`Post "` + likesURL + fakeig.CarouselMediaID + `/like/": reset`)})
	out := likeOf(newTestBridge(t, &fakeIG{}, withREST(rest))).Body.String() + logged.String()
	if !strings.Contains(out, "social route failed") {
		t.Fatalf("nothing was logged: %s", out)
	}
	for _, private := range []string{fakeig.CarouselMediaID, fakeig.CarouselShortcode} {
		if strings.Contains(out, private) {
			t.Errorf("%q leaked: %s", private, out)
		}
	}
}

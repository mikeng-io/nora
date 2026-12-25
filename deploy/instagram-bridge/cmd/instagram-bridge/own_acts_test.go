package main

// The follow and the comment of her own, over the same wired bridge and fakes as a like
// (social_write_test.go).

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/gateway/instameow/fakeig"

	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
)

const (
	testFollowDocID  = "95"
	testCommentDocID = "96"

	accountTarget = "account:4001"
	words         = `Synthetic words <about> "it" 🌸`
)

func withOwnActs(likes *fakeig.Likes) bridgeOpt {
	return func(o *gateway.Options) {
		withLikes(likes)(o)
		o.Docs.Follow, o.Docs.Comment = testFollowDocID, testCommentDocID
	}
}

func follow(b *testBridge) *httptest.ResponseRecorder { return act(b, "user_follow", accountTarget) }

func commentOn(b *testBridge, target, text string) *httptest.ResponseRecorder {
	body, _ := json.Marshal(map[string]string{
		"account": "primary", "operation": "media_comment", "canonical_target_id": target, "text": text,
	})
	return social(b, http.MethodPost, "/social/actions", string(body))
}

func comment(b *testBridge) *httptest.ResponseRecorder {
	return commentOn(b, "post:"+fakeig.CarouselShortcode, words)
}

var ownActs = map[string]func(*testBridge) *httptest.ResponseRecorder{"follow": follow, "comment": comment}

func TestAFollowAndACommentAreEachSentOnceInTheWebClientsVariables(t *testing.T) {
	said, _ := json.Marshal(words)
	for name, want := range map[string]fakeig.DocRequest{
		"follow": {FriendlyName: fakeig.FollowDocument, DocID: testFollowDocID, Referer: "https://www.instagram.com/",
			Variables: `{"target_user_id":"4001","container_module":"profile","nav_chain":""}`},
		"comment": {FriendlyName: fakeig.CommentDocument, DocID: testCommentDocID,
			Referer:   "https://www.instagram.com/p/" + fakeig.CarouselShortcode + "/",
			Variables: `{"data":{"comment_text":` + string(said) + `,"media_id":"` + fakeig.CarouselMediaID + `"},"root_connections":[]}`},
	} {
		likes := &fakeig.Likes{}
		rec := ownActs[name](newTestBridge(t, &fakeIG{}, withOwnActs(likes)))
		if rec.Code != http.StatusOK || strings.TrimSpace(rec.Body.String()) != `{"ok":true}` {
			t.Fatalf("%s answered %d: %s", name, rec.Code, rec.Body.String())
		}
		want.Endpoint = "https://www.instagram.com/api/graphql"
		if calls := likes.Calls(); len(calls) != 1 || calls[0] != want {
			t.Errorf("%s sent %+v, want one %+v", name, calls, want)
		}
	}
}

func TestAnActWithoutItsDocumentOrWithAWrongTargetOrTextIsNotSent(t *testing.T) {
	likes := &fakeig.Likes{}
	unset := newTestBridge(t, &fakeIG{}, withLikes(likes))
	for _, call := range ownActs {
		wantFailure(t, call(unset), http.StatusNotImplemented, "unsupported")
	}
	twice := newTestBridge(t, &fakeIG{}, withOwnActs(likes), withDocs(gateway.QueryDocs{Follow: "1", Comment: "1"}))
	wantFailure(t, follow(twice), http.StatusNotImplemented, "unsupported")

	b := newTestBridge(t, &fakeIG{}, withOwnActs(likes))
	for _, target := range []string{"", "account:", "account:0", "account:x", "post:" + fakeig.CarouselShortcode,
		"account:" + strings.Repeat("9", 20)} {
		wantFailure(t, act(b, "user_follow", target), http.StatusBadRequest, "invalid_target")
	}
	for _, target := range []string{"", accountTarget, storyTarget} {
		wantFailure(t, commentOn(b, target, words), http.StatusBadRequest, "invalid_target")
	}
	for _, text := range []string{"", " \n ", strings.Repeat("x", 321)} {
		wantFailure(t, commentOn(b, "post:"+fakeig.CarouselShortcode, text), http.StatusBadRequest, "invalid_text")
	}
	if n := len(likes.Calls()); n != 0 {
		t.Fatalf("%d requests reached Instagram", n)
	}
	// The longest one, escaped as Nora's client writes it: twelve bytes a character.
	longest := `{"account":"primary","operation":"media_comment","canonical_target_id":"post:` +
		fakeig.CarouselShortcode + `","text":"` + strings.Repeat(`\ud83c\udf38`, 320) + `"}`
	if rec := social(b, http.MethodPost, "/social/actions", longest); rec.Code != http.StatusOK || len(likes.Calls()) != 1 {
		t.Fatalf("the longest comment answered %d: %s", rec.Code, rec.Body.String())
	}
}

func TestOnlyTheAnswerItselfSaysAFollowOrACommentWasTaken(t *testing.T) {
	friendship := func(status, rest string) string {
		return `{"data":{"xdt_create_friendship":{"friendship_status":` + status + `}}` + rest + `}`
	}
	created := func(comment string) string { return `{"data":{"xig_comment_create":{"comment":` + comment + `}}}` }
	// What the web client's own code reads off a refused comment.
	coded := func(code string) string {
		return `{"data":{"xig_comment_create":null},"errors":[{"message":"no","extensions":{"code":"` + code + `"}}]}`
	}
	neither := `{"following":false,"outgoing_request":false}`
	for name, tc := range map[string]struct {
		call   string
		answer fakeig.RESTAnswer
		status int
		code   string
	}{
		"asked to follow":  {"follow", fakeig.RESTAnswer{Body: friendship(`{"following":false,"outgoing_request":true}`, "")}, 200, ""},
		"neither":          {"follow", fakeig.RESTAnswer{Body: friendship(neither, "")}, 502, "uncertain"},
		"no status":        {"follow", fakeig.RESTAnswer{Body: friendship(`null`, "")}, 502, "uncertain"},
		"no root":          {"follow", fakeig.RESTAnswer{Body: `{"data":{}}`}, 502, "uncertain"},
		"do you know them": {"follow", fakeig.RESTAnswer{Body: `{"data":{"xdt_create_friendship":null},"errors":[{"message":"growth_friction_dialog"}]}`}, 422, "refused"},
		"friction by code": {"follow", fakeig.RESTAnswer{Body: friendship(neither, `,"errors":[{"message":"x","extensions":{"code":"INSTAGRAM__GROWTH_FRICTION"}}]`)}, 422, "refused"},
		"friction by name": {"follow", fakeig.RESTAnswer{Body: `{"errors":[{"message":"x","exception_name":"GrowthFrictionException"}]}`}, 422, "refused"},
		"spam dialog":      {"follow", fakeig.RESTAnswer{Body: `{"errors":[{"message":"x","description":"{\"feedback_action\":\"report_problem\"}"}]}`}, 403, "writes_blocked"},

		"no comment":      {"comment", fakeig.RESTAnswer{Body: created(`null`)}, 502, "uncertain"},
		"without an id":   {"comment", fakeig.RESTAnswer{Body: created(`{"text":"a"}`)}, 502, "uncertain"},
		"without words":   {"comment", fakeig.RESTAnswer{Body: created(`{"pk":"7001"}`)}, 502, "uncertain"},
		"an unknown code": {"comment", fakeig.RESTAnswer{Body: coded("SOMETHING_ELSE")}, 502, "uncertain"},
		"a like's root":   {"comment", fakeig.RESTAnswer{Body: fakeig.LikedJSON}, 502, "uncertain"},
		"rate limit":      {"comment", fakeig.RESTAnswer{Body: coded("INSTAGRAM__COMMENT_RATE_LIMIT")}, 429, "http_429"},
		"blocked":         {"comment", fakeig.RESTAnswer{Body: coded("BLOCKED_BY_IAF")}, 403, "writes_blocked"},
		"comments off":    {"comment", fakeig.RESTAnswer{Body: coded("COMMENTS_DISABLED")}, 422, "refused"},
		"duplicate":       {"comment", fakeig.RESTAnswer{Body: coded("DUPLICATE")}, 422, "refused"},
		"a mention":       {"comment", fakeig.RESTAnswer{Body: coded("NON_MENTIONABLE_USERS")}, 422, "refused"},
		"the audience":    {"comment", fakeig.RESTAnswer{Body: coded("NOT_IN_COMMENT_AUDIENCE")}, 422, "refused"},

		// People's own words are no block: in a comment that is there, and in an account's name.
		"words in a comment":  {"comment", fakeig.RESTAnswer{Body: created(`{"pk":"7001","text":"feedback_required sentry_block"}`)}, 200, ""},
		"words and no id":     {"comment", fakeig.RESTAnswer{Body: created(`{"text":"feedback_required sentry_block"}`)}, 502, "uncertain"},
		"words in a name":     {"follow", fakeig.RESTAnswer{Body: `{"data":{"xdt_create_friendship":{"username":"sentry_block","full_name":"feedback_required"}}}`}, 502, "uncertain"},
		"words, then the end": {"comment", fakeig.RESTAnswer{Body: `{"data":{"xig_comment_create":{"comment":{"text":"sentry_block`}, 502, "uncertain"},
	} {
		t.Run(name, func(t *testing.T) {
			likes := likesAnswering(tc.answer)
			rec := ownActs[tc.call](newTestBridge(t, &fakeIG{}, withOwnActs(likes)))
			if tc.code != "" {
				wantFailure(t, rec, tc.status, tc.code)
			} else if rec.Code != tc.status {
				t.Fatalf("answered %d: %s", rec.Code, rec.Body.String())
			}
			if n := len(likes.Calls()); n != 1 {
				t.Errorf("%d requests, want 1 and no retry", n)
			}
		})
	}
}

func TestPushbackOnAFollowOrACommentStopsEveryWrite(t *testing.T) {
	for name, tc := range map[string]struct {
		answer fakeig.RESTAnswer
		status int
		code   string
		later  int
		then   string
	}{
		"checkpoint": {fakeig.RESTAnswer{Status: 400, Body: `{"message":"checkpoint_required"}`}, 409, "needs_human", 409, "needs_human"},
		"429":        {fakeig.RESTAnswer{Status: 429}, 429, "http_429", 403, "writes_blocked"},
		"block":      {fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required"}`}, 403, "writes_blocked", 403, "writes_blocked"},
	} {
		for route, call := range ownActs {
			t.Run(name+" on the "+route, func(t *testing.T) {
				likes := likesAnswering(tc.answer)
				b := newTestBridge(t, &fakeIG{}, withOwnActs(likes))
				wantFailure(t, call(b), tc.status, tc.code)
				likes.Answer(fakeig.RESTAnswer{Body: fakeig.LikedJSON})
				for _, other := range []func(*testBridge) *httptest.ResponseRecorder{likeOf, follow, comment} {
					wantFailure(t, other(b), tc.later, tc.then)
				}
				if n := len(likes.Calls()); n != 1 {
					t.Errorf("%d requests, want the first alone", n)
				}
			})
		}
	}
}

// profileAnswering stands in for the profile document the account read sends.
type profileAnswering struct {
	answer fakeig.RESTAnswer
	asked  []string
}

func (p *profileAnswering) MakeGraphQLRequest(_ context.Context, name string, variables any) (*http.Response, []byte, error) {
	raw, _ := json.Marshal(variables)
	p.asked = append(p.asked, name+" "+string(raw))
	if p.answer.Err != nil {
		return nil, nil, p.answer.Err
	}
	status := p.answer.Status
	if status == 0 {
		status = http.StatusOK
	}
	var err error
	if status >= 400 {
		err = fmt.Errorf("%w %d", httpclient.ErrUnexpectedError, status)
	}
	return &http.Response{StatusCode: status}, []byte(p.answer.Body), err
}

func profileOf(id, status string) string {
	return `{"data":{"user":{"id":"` + id + `","pk":"` + id + `","full_name":"sentry_block","friendship_status":` + status + `}}}`
}

func followState(b *testBridge) *httptest.ResponseRecorder {
	return social(b, http.MethodGet, "/social/state?account=primary&canonical_target_id="+accountTarget, "")
}

func TestTheFollowStateIsReadOffTheProfileAndNeverGuessed(t *testing.T) {
	for name, tc := range map[string]struct {
		answer fakeig.RESTAnswer
		want   string
		status int
		code   string
	}{
		"following": {fakeig.RESTAnswer{Body: profileOf("4001", `{"following":true,"outgoing_request":false}`)}, `{"following":true,"requested":false}`, 200, ""},
		"requested": {fakeig.RESTAnswer{Body: profileOf("4001", `{"following":false,"outgoing_request":true}`)}, `{"following":false,"requested":true}`, 200, ""},
		"neither":   {fakeig.RESTAnswer{Body: profileOf("4001", `{"following":false,"outgoing_request":false}`)}, `{"following":false,"requested":false}`, 200, ""},

		"another account": {fakeig.RESTAnswer{Body: profileOf("5", `{"following":true,"outgoing_request":false}`)}, "", 502, "uncertain"},
		"one field":       {fakeig.RESTAnswer{Body: profileOf("4001", `{"following":false}`)}, "", 502, "uncertain"},
		"no user":         {fakeig.RESTAnswer{Body: `{"data":{"user":null}}`}, "", 502, "uncertain"},
		"an error":        {fakeig.RESTAnswer{Body: `{"errors":[{"message":"no 4001"}]}`}, "", 502, "uncertain"},
		// The name in this account's profile reads like a block, and is none.
		"words in a name": {fakeig.RESTAnswer{Body: `{"data":{"user":{"full_name":"sentry_block"}},"errors":[{"message":"no"}]}`}, "", 502, "uncertain"},
		"lost":            {fakeig.RESTAnswer{Err: errors.New("reset, reading 4001")}, "", 502, "uncertain"},
		"429":             {fakeig.RESTAnswer{Status: 429, Body: `{}`}, "", 429, "http_429"},
		"block":           {fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required"}`}, "", 403, "writes_blocked"},
		"checkpoint":      {fakeig.RESTAnswer{Status: 400, Body: `{"message":"checkpoint_required"}`}, "", 409, "needs_human"},
	} {
		t.Run(name, func(t *testing.T) {
			issuer, likes := &profileAnswering{answer: tc.answer}, &fakeig.Likes{}
			b := newTestBridge(t, &fakeIG{}, withOwnActs(likes), withIssuer(issuer))
			rec := followState(b)
			if tc.code == "" {
				if got := strings.TrimSpace(rec.Body.String()); rec.Code != tc.status || got != tc.want {
					t.Fatalf("answered %d %s, want %s", rec.Code, got, tc.want)
				}
			} else {
				wantFailure(t, rec, tc.status, tc.code)
				if strings.Contains(rec.Body.String(), "4001") {
					t.Errorf("the answer names the account: %s", rec.Body.String())
				}
			}
			if len(issuer.asked) != 1 || !strings.HasPrefix(issuer.asked[0], "PolarisProfilePageContentQuery ") ||
				!strings.Contains(issuer.asked[0], `"4001"`) {
				t.Errorf("asked %v", issuer.asked)
			}
			if tc.status == 429 || tc.status == 403 {
				wantFailure(t, follow(b), http.StatusForbidden, "writes_blocked")
			}
		})
	}
}

func TestAFollowAndACommentLeaveNoWordsOrIdsInTheLogOrTheError(t *testing.T) {
	var logged bytes.Buffer
	old := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&logged, nil)))
	defer slog.SetDefault(old)
	named := fakeig.CarouselMediaID + " at /p/" + fakeig.CarouselShortcode + " by 4001: " + "Synthetic words"
	out := ""
	for _, call := range ownActs {
		for _, answer := range []fakeig.RESTAnswer{
			{Err: errors.New("reset, sending " + named)},
			{Body: `{"errors":[{"message":"` + named + `","summary":"` + named + `","description":"` + named + `"}]}`},
		} {
			out += call(newTestBridge(t, &fakeIG{}, withOwnActs(likesAnswering(answer)))).Body.String()
		}
	}
	out += logged.String()
	if !strings.Contains(out, "social route failed") {
		t.Fatalf("nothing was logged: %s", out)
	}
	for _, private := range []string{fakeig.CarouselMediaID, fakeig.CarouselShortcode, "4001", "Synthetic words"} {
		if strings.Contains(out, private) {
			t.Errorf("%q leaked: %s", private, out)
		}
	}
}

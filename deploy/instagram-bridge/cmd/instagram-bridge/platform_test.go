package main

// The contract over the real gateway and the measured wire (fakeig): which of a chat's two ids goes
// out, what a roster may not leave out, how Instagram's own refusals end an act, and that nothing
// anybody wrote is in a span, a log or an answer.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"

	"go.mau.fi/mautrix-meta/pkg/instameow/slidetypes"
	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
	"go.mau.fi/mautrix-meta/pkg/messagix/types"
	"go.opentelemetry.io/otel/trace"
)

const noraCredential = "nora_service_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"

func recogniserOf(credential string) string {
	sum := sha256.Sum256([]byte(credential))
	return "sha256:" + hex.EncodeToString(sum[:])
}

// memoryLedger does every act it is given once. The real one is held to its words over Postgres in
// internal/bridge.
type memoryLedger struct {
	mu   sync.Mutex
	rows map[string]*bridge.ActionRow
}

func (m *memoryLedger) Begin(_ context.Context, a bridge.Act) (bridge.BeginOutcome, *bridge.ActionRow, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.rows == nil {
		m.rows = map[string]*bridge.ActionRow{}
	}
	if row := m.rows[a.ID]; row != nil {
		return bridge.BeginReplay, row, nil
	}
	if a.NotYet {
		return bridge.BeginNotYet, nil, nil
	}
	request, err := json.Marshal(a.Request)
	m.rows[a.ID] = &bridge.ActionRow{ActionID: a.ID, OwnerKind: a.OwnerKind, OwnerID: a.OwnerID, Op: a.Op,
		Request: request, State: bridge.ActionStarted}
	return bridge.BeginExecute, nil, err
}

func (*memoryLedger) InAnotherRoom(context.Context, string, string) (bool, error) { return false, nil }

func (m *memoryLedger) Get(_ context.Context, id string) (*bridge.ActionRow, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.rows[id], nil
}

func (m *memoryLedger) Finish(_ context.Context, id, state, _ string, refs []string, ms *int64, kind, message string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	row := m.rows[id]
	row.State, row.PlatformRefs, row.PlatformMS = state, refs, ms
	if kind != "" {
		row.Error, _ = json.Marshal(map[string]string{"kind": kind, "message": message})
	}
	return nil
}

// platform asks the contract as Nora, in a trace of hers. The answer is the status, the envelope and
// its bytes.
func (b *testBridge) platform(t *testing.T, path string, body map[string]any) (map[string]any, string) {
	t.Helper()
	raw, err := json.Marshal(body)
	if err != nil {
		t.Fatal(err)
	}
	request := httptest.NewRequest(http.MethodPost, "/v1/platform/"+path, strings.NewReader(string(raw)))
	request.Header.Set("Authorization", "Bearer "+noraCredential)
	request.Header.Set("traceparent", "00-"+incomingTraceID+"-"+incomingParent+"-01")
	recorder := httptest.NewRecorder()
	b.part.Handler().ServeHTTP(recorder, request)
	var said map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &said); err != nil || said["outcome"] == nil {
		t.Fatalf("no envelope: %d %s", recorder.Code, recorder.Body.String())
	}
	return said, recorder.Body.String()
}

func operation(id, kind string, fields map[string]any) map[string]any {
	op := map[string]any{"id": id, "kind": kind, "subject": threadShort, "direct": false,
		"authority": map[string]any{"kind": "work", "id": "w-1", "generation": 1}}
	for name, value := range fields {
		op[name] = value
	}
	return op
}

func (b *testBridge) do(t *testing.T, op map[string]any) (outcome string, reason any) {
	t.Helper()
	said, _ := b.platform(t, "operations", op)
	item, _ := said["payload"].(map[string]any)
	return said["outcome"].(string), item["reason"]
}

func (b *testBridge) members(t *testing.T, room string) (string, []map[string]any) {
	t.Helper()
	said, _ := b.platform(t, "queries", map[string]any{"collection": "members", "room": room})
	var page struct{ Items []map[string]any }
	raw, _ := json.Marshal(said["payload"])
	_ = json.Unmarshal(raw, &page)
	return said["outcome"].(string), page.Items
}

var (
	someText   = map[string]any{"text": "hi", "quote": map[string]any{"id": "mid.$theirs", "account": "186217604552756", "sent_at": "2026-12-24T10:00:00Z"}}
	someEmoji  = map[string]any{"subject": "mid.$theirs", "room": threadShort, "emoji": "👍"}
	everyWrite = []map[string]any{operation("send", "send", someText), operation("react", "react", someEmoji), operation("typing", "show_typing", nil)}
)

// Every act names the chat by its SHORT id: a reaction with the long one is accepted and lands
// nowhere, and the fake does the same.
func TestEveryActNamesTheChatByItsShortID(t *testing.T) {
	f := &fakeIG{SentTimestampMS: 1700000000123}
	b := newTestBridge(t, f)
	for _, op := range everyWrite {
		if outcome, reason := b.do(t, op); outcome != "complete" {
			t.Errorf("%s: %s %v", op["kind"], outcome, reason)
		}
	}
	if got := *f.TextReq.IGThreadIGID; got != threadShort || *f.TextReq.ReplyToMessageID != "mid.$theirs" {
		t.Errorf("the text went to %s", got)
	}
	if got := f.ReactReq.Input; got.ThreadID != threadShort || got.MessageID != "mid.$theirs" {
		t.Errorf("the reaction went to %+v", got)
	}
	if fmt.Sprint(f.Typing, f.TypingValues) != "["+threadShort+"] [true]" {
		t.Errorf("typing went to %v %v", f.Typing, f.TypingValues)
	}
	outcome, _ := b.do(t, operation("away", "react", map[string]any{"subject": "mid.$theirs", "room": threadShort, "emoji": "👍", "remove": true}))
	if outcome != "complete" || f.ReactReq.Input.ReactionStatus == slidetypes.ReactionStatusCreated {
		t.Errorf("a reaction was not taken away: %s %v", outcome, f.ReactReq.Input.ReactionStatus)
	}
}

// How Instagram's own answers end an act: refused is refused, and what may have happened is
// uncertain.
func TestHowInstagramsAnswersEndASend(t *testing.T) {
	graphQL := (&types.ErrorResponse{Errors: []*types.GraphQLError{{Message: "refused", Summary: "Query error", Code: 1675030}}}).AsError()
	for name, c := range map[string]struct {
		fake    *fakeIG
		opt     bridgeOpt
		outcome string
		reason  any
	}{
		"too long":                  {fake: &fakeIG{SendErr: errors.New("Message Too Long")}, outcome: "rejected", reason: "too_large"},
		"a challenge meanwhile":     {fake: &fakeIG{SendErr: httpclient.ErrCheckpointRequired}, outcome: "rejected", reason: "checkpoint"},
		"a refusal":                 {fake: &fakeIG{SendErr: graphQL}, outcome: "rejected", reason: "upstream"},
		"a lost connection":         {fake: &fakeIG{SendErr: errors.New("read: connection reset by peer")}, outcome: "uncertain"},
		"accepted without an id":    {fake: &fakeIG{EmptySend: true}, outcome: "uncertain"},
		"a challenge at the lookup": {fake: &fakeIG{FetchErr: httpclient.ErrCheckpointRequired}, outcome: "rejected", reason: "checkpoint"},
		"a chat that is not found":  {fake: &fakeIG{FetchErr: errors.New("nothing usable")}, outcome: "rejected", reason: "unavailable"},
		"reconnecting":              {fake: &fakeIG{}, opt: withNoClient(), outcome: "unavailable"},
	} {
		opts := []bridgeOpt{}
		if c.opt != nil {
			opts = append(opts, c.opt)
		}
		b := newTestBridge(t, c.fake, opts...)
		if outcome, reason := b.do(t, operation("a", "send", someText)); outcome != c.outcome || reason != c.reason {
			t.Errorf("%s: %s %v, want %s %v", name, outcome, reason, c.outcome, c.reason)
		}
	}
}

// A session that waits for a person is not touched: asking a challenged account again is how a
// captcha becomes a ban.
func TestAChallengedSessionIsLeftAlone(t *testing.T) {
	for _, state := range []domain.SessionState{domain.StateCheckpointed, domain.StateLoggedOut} {
		f := &fakeIG{}
		b := newTestBridge(t, f, withState(state, "challenge required"))
		for _, op := range everyWrite {
			if outcome, reason := b.do(t, op); outcome != "rejected" || reason != "checkpoint" {
				t.Errorf("%s: %s: %s %v", state, op["kind"], outcome, reason)
			}
		}
		if outcome, _ := b.members(t, threadShort); outcome != "unavailable" {
			t.Errorf("%s: who is in a chat: %s", state, outcome)
		}
		if f.Fetches > 0 || f.TextReq != nil || f.ReactReq != nil || len(f.Typing) > 0 || len(f.GetThreadIDs) > 0 {
			t.Errorf("%s: something reached Instagram", state)
		}
	}
}

// Typing alone needs the socket; everything else is plain HTTPS and goes out while it reconnects.
func TestOnlyTypingNeedsTheSocket(t *testing.T) {
	b := newTestBridge(t, &fakeIG{}, withConnected(false))
	for _, op := range everyWrite {
		want := "complete"
		if op["kind"] == "show_typing" {
			want = "rejected"
		}
		if outcome, _ := b.do(t, op); outcome != want {
			t.Errorf("%s: %s, want %s", op["kind"], outcome, want)
		}
	}
}

// Each member by the messaging id, which is what a mention and a message name somebody by. The
// public id is another space, and no rule tells the two apart.
func TestAMemberIsNamedByTheMessagingID(t *testing.T) {
	f := &fakeIG{}
	outcome, members := newTestBridge(t, f).members(t, threadShort)
	want := `[{"accounts":["18457536310970624"],"bot":null,"id":"18457536310970624","name":"third_member","names":["third_member"]},` +
		`{"accounts":["186217604552756"],"bot":null,"id":"186217604552756","name":"Miles","names":["Miles","nka_bpumvg"]}]`
	if got, _ := json.Marshal(members); outcome != "ok" || string(got) != want {
		t.Errorf("%s %s\nwant %s", outcome, got, want)
	}
	if fmt.Sprint(f.GetThreadIDs) != "["+threadShort+"]" {
		t.Errorf("the chat was read as %v", f.GetThreadIDs)
	}
}

// A roster that is short of somebody is acted on as the whole room, so one that cannot be complete
// is none.
func TestARosterIsWholeOrNone(t *testing.T) {
	self := &slidetypes.User{InteropMessagingUserFBID: selfFBID, ID: "79597894900", Username: "not_____nora"}
	for name, c := range map[string]struct {
		fake *fakeIG
		opt  bridgeOpt
		want int // members; -1 for no answer at all
	}{
		"her own account is no member":    {fake: &fakeIG{ThreadUsersSet: true, ThreadUsers: append([]*slidetypes.User{self}, measuredUsers...)}, want: 2},
		"nobody at all":                   {fake: &fakeIG{ThreadUsersSet: true}, want: -1},
		"a chat that reads back absent":   {fake: &fakeIG{NoThread: true}, want: -1},
		"somebody without a messaging id": {fake: &fakeIG{ThreadUsersSet: true, ThreadUsers: []*slidetypes.User{measuredUsers[0], {ID: "72038255145", Username: "third_member"}}}, want: -1},
		"a challenge during the read":     {fake: &fakeIG{ThreadErr: httpclient.ErrCheckpointRequired}, want: -1},
		"a session being built":           {fake: &fakeIG{}, opt: withNoClient(), want: -1},
	} {
		opts := []bridgeOpt{}
		if c.opt != nil {
			opts = append(opts, c.opt)
		}
		outcome, members := newTestBridge(t, c.fake, opts...).members(t, threadShort)
		if (c.want < 0) != (outcome == "unavailable") || len(members) != max(c.want, 0) {
			t.Errorf("%s: %s with %d members", name, outcome, len(members))
		}
	}
}

// A room that is no chat of Instagram's never becomes a question to it. The last is a chat's LONG
// id: digits alone, and of the wrong space.
func TestARoomThatIsNoneAsksNothing(t *testing.T) {
	f := &fakeIG{}
	b := newTestBridge(t, f)
	for i, room := range []string{"abc", "-1", "0", "12a4", threadLong} {
		if outcome, reason := b.do(t, operation(fmt.Sprint(i), "send", map[string]any{"text": "hi", "subject": room})); outcome != "rejected" || reason != "no_such_room" {
			t.Errorf("a send to %q: %s %v", room, outcome, reason)
		}
		if outcome, _ := b.members(t, room); outcome != "nothing_found" {
			t.Errorf("who is in %q: %s", room, outcome)
		}
	}
	if f.Fetches > 0 || f.TextReq != nil || len(f.GetThreadIDs) > 0 {
		t.Error("something reached Instagram")
	}
}

// One request is one span in Nora's trace, with a span under it for each call to Instagram.
func TestAnActIsTracedWithEveryCallItMakes(t *testing.T) {
	for i, upstream := range [][]string{
		{"instagram.FetchThreadID", "instagram.SendMessage"},
		{"instagram.FetchThreadID", "instagram.SendReaction"},
		{"instagram.FetchThreadID", "instagram.SetTyping"},
	} {
		rec := recordSpans(t)
		newTestBridge(t, &fakeIG{}).do(t, everyWrite[i])
		server, deliver := spanNamed(t, rec, "POST /v1/platform/operations"), spanNamed(t, rec, "queue.deliver")
		if got := server.SpanContext().TraceID().String(); got != incomingTraceID || server.SpanKind() != trace.SpanKindServer {
			t.Errorf("the request is a %v span of %s, want the caller's trace", server.SpanKind(), got)
		}
		if deliver.Parent().SpanID() != server.SpanContext().SpanID() {
			t.Error("the act is not under its request")
		}
		var calls []string
		for _, s := range rec.Ended() {
			if s.Parent().SpanID() == deliver.SpanContext().SpanID() {
				calls = append(calls, s.Name())
			}
		}
		if fmt.Sprint(calls) != fmt.Sprint(upstream) {
			t.Errorf("calls = %v, want %v", calls, upstream)
		}
	}
}

// Instagram can quote what it refused. None of it may pass on: not in a span, a log or the answer.
func TestTheWordsOfAMessageStayInIt(t *testing.T) {
	const secret = "the-words-somebody-wrote-8a2d4"
	for name, c := range map[string]struct {
		fake *fakeIG
		opts []bridgeOpt
	}{
		"sent":              {fake: &fakeIG{}},
		"too long":          {fake: &fakeIG{SendErr: fmt.Errorf("Message Too Long: %s", secret)}},
		"a challenge":       {fake: &fakeIG{SendErr: fmt.Errorf("%w: %s", httpclient.ErrCheckpointRequired, secret)}},
		"a refusal":         {fake: &fakeIG{SendErr: (&types.ErrorResponse{Errors: []*types.GraphQLError{{Message: "refused " + secret, Summary: "Query error", Code: 1675030}}}).AsError()}},
		"without a name":    {fake: &fakeIG{SendErr: fmt.Errorf("upstream said %q", secret)}},
		"without an id":     {fake: &fakeIG{EmptySend: true}},
		"a lookup":          {fake: &fakeIG{FetchErr: errors.New("nothing usable")}},
		"a waiting session": {fake: &fakeIG{}, opts: []bridgeOpt{withState(domain.StateCheckpointed, "captcha")}},
	} {
		rec, logs := recordSpans(t), captureLogs(t)
		b := newTestBridge(t, c.fake, c.opts...)
		_, answer := b.platform(t, "operations", operation("a", "send", map[string]any{"text": secret}))
		t.Run(name, func(t *testing.T) { assertNothingCarries(t, rec, logs, answer, secret, "message") })
	}
}

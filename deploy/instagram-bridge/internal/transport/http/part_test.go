package httptransport

// The bridge's part of Nora's API over fake ports: who reaches what, what is refused before anything
// is asked, how an act ends in the record, and that nothing of it reaches a log. What every bridge
// has in common is held by the one examination (tests/README.md).

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"maps"
	"math"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"

	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// --- fakes ----------------------------------------------------------------------------------------

// fakeMessaging is a chat that keeps what went out, in order. An error in `errs` is the answer to
// that call, counted from 0.
type fakeMessaging struct {
	mu      sync.Mutex
	out     []string
	replies []string
	mention []domain.Mention
	uploads []domain.Upload
	errs    map[int]error
	lookup  error
	silent  bool // a reaction is accepted and not shown
	thread  domain.Thread
	reads   int
	slow    chan struct{} // held until closed
	waiting atomic.Int32  // how many were ever held by it
}

func (f *fakeMessaging) call(what string) error {
	if f.slow != nil {
		f.waiting.Add(1)
		<-f.slow
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.out = append(f.out, what)
	return f.errs[len(f.out)-1]
}

func (f *fakeMessaging) went() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return slices.Clone(f.out)
}

func (f *fakeMessaging) ResolveThread(_ context.Context, short domain.ThreadFBID) (domain.ThreadRef, error) {
	return domain.ThreadRef{Short: short}, f.lookup
}

func (f *fakeMessaging) SendText(_ context.Context, _ domain.ThreadRef, text string, mentions []domain.Mention, replyTo string) (domain.Sent, error) {
	if err := f.call("text " + text); err != nil {
		return domain.Sent{}, err
	}
	f.mention, f.replies = mentions, append(f.replies, replyTo)
	return domain.Sent{ID: "mid.$text", TimestampMS: 1700000000123}, nil
}

func (f *fakeMessaging) SendMedia(_ context.Context, _ domain.ThreadRef, upload domain.Upload, replyTo string) (domain.Sent, error) {
	if err := f.call("media " + upload.Filename); err != nil {
		return domain.Sent{}, err
	}
	f.uploads, f.replies = append(f.uploads, upload), append(f.replies, replyTo)
	return domain.Sent{ID: "mid.$media", TimestampMS: 1700000000999}, nil
}

func (f *fakeMessaging) React(_ context.Context, _ domain.ThreadRef, messageID, emoji string, remove bool) (bool, error) {
	return !f.silent, f.call(fmt.Sprintf("react %s %s %v", messageID, emoji, remove))
}

func (f *fakeMessaging) Typing(_ context.Context, _ domain.ThreadRef, typing bool) error {
	return f.call(fmt.Sprintf("typing %v", typing))
}

func (f *fakeMessaging) Members(context.Context, domain.ThreadRef) (domain.Thread, error) {
	if f.slow != nil {
		f.waiting.Add(1)
		<-f.slow
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.reads++
	return f.thread, nil
}

// fakeLedger is `bridge_action` in memory. internal/bridge holds the real one to the same over
// Postgres.
type fakeLedger struct {
	mu        sync.Mutex
	rows      map[string]*bridge.ActionRow
	acts      []bridge.Act
	deny      bool
	finishErr error
	beginErr  error
	slow      chan struct{}     // when set, what holds up the writing down
	rooms     map[string]string // by message, the room Nora has it in
	findErr   error
}

func (f *fakeLedger) InAnotherRoom(_ context.Context, messageID, room string) (bool, error) {
	in, has := f.rooms[messageID]
	return has && in != room, f.findErr
}

func (f *fakeLedger) Begin(ctx context.Context, a bridge.Act) (bridge.BeginOutcome, *bridge.ActionRow, error) {
	if f.slow != nil {
		select {
		case <-ctx.Done():
			return 0, nil, ctx.Err()
		case <-f.slow:
		}
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.beginErr != nil {
		return 0, nil, f.beginErr
	}
	hash, request, err := bridge.RequestHash(a.Request)
	if err != nil {
		return 0, nil, err
	}
	if row := f.rows[a.ID]; row != nil {
		if row.RequestHash != hash {
			return bridge.BeginConflict, nil, nil
		}
		return bridge.BeginReplay, row, nil
	}
	if f.deny {
		return bridge.BeginDenied, nil, nil
	}
	if a.NotYet {
		return bridge.BeginNotYet, nil, nil
	}
	if f.rows == nil {
		f.rows = map[string]*bridge.ActionRow{}
	}
	f.acts = append(f.acts, a)
	f.rows[a.ID] = &bridge.ActionRow{ActionID: a.ID, OwnerKind: a.OwnerKind, OwnerID: a.OwnerID,
		OwnerGeneration: a.OwnerGeneration, Op: a.Op, Request: request, RequestHash: hash,
		State: bridge.ActionStarted, CreatedAt: time.Now()}
	return bridge.BeginExecute, nil, nil
}

func (f *fakeLedger) Get(_ context.Context, id string) (*bridge.ActionRow, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	row := f.rows[id]
	if row == nil {
		return nil, nil
	}
	is := *row
	return &is, nil
}

func (f *fakeLedger) Finish(_ context.Context, id, state, ref string, refs []string, ms *int64, kind, message string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.finishErr != nil {
		return f.finishErr
	}
	row := f.rows[id]
	row.State, row.PlatformRefs, row.PlatformMS = state, refs, ms
	if ref != "" {
		row.PlatformRef = &ref
	}
	if kind != "" {
		row.Error, _ = json.Marshal(map[string]string{"kind": kind, "message": message})
	}
	return nil
}

// --- the part under test --------------------------------------------------------------------------

func credentialOf(who string) string {
	return "nora_service_" + strings.Repeat(who[:1], 43)
}

func recogniserOf(credential string) string {
	sum := sha256.Sum256([]byte(credential))
	return "sha256:" + hex.EncodeToString(sum[:])
}

var signedIn = domain.Session{State: domain.StateAuthenticated, Connected: true, HasClient: true,
	Self: domain.Self{FBID: "100000000000001", IGID: "10000001", Username: "nora_example"}}

type world struct {
	part   *Part
	chat   *fakeMessaging
	ledger *fakeLedger
	files  string
	url    string
}

type changing struct{ now *domain.Session }

func (c changing) Snapshot() domain.Session { return *c.now }

func newWorld(t *testing.T, change ...func(*world, *domain.Session)) *world {
	t.Helper()
	files := t.TempDir()
	custody, err := bridge.NewCustody(files)
	if err != nil {
		t.Fatal(err)
	}
	callers := &Callers{}
	for _, one := range []Caller{Nora, Projection, operator, {Name: "another"}} {
		if err := callers.Add(one, recogniserOf(credentialOf(one.Name))); err != nil {
			t.Fatal(err)
		}
	}
	now := signedIn
	w := &world{chat: &fakeMessaging{}, ledger: &fakeLedger{}, files: files}
	w.part = &Part{Callers: callers, Store: w.ledger, Custody: custody, Metrics: bridge.NewMetrics(),
		NotCapturing: func() string { return "" }}
	for _, f := range change {
		f(w, &now)
	}
	w.part.App = app.New(changing{&now}, w.chat, failingPorts{err: errors.New("no social read is made here")})
	server := httptest.NewServer(w.part.Handler())
	t.Cleanup(server.Close)
	w.url = server.URL
	return w
}

func (w *world) ask(t *testing.T, who, method, path, body string, headers ...string) (int, map[string]any) {
	t.Helper()
	request, err := http.NewRequest(method, w.url+path, strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	if who != "" {
		request.Header.Set("Authorization", "Bearer "+credentialOf(who))
	}
	for i := 0; i < len(headers); i += 2 {
		request.Header.Set(headers[i], headers[i+1])
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	raw, err := io.ReadAll(response.Body)
	if err != nil {
		t.Fatal(err)
	}
	var said map[string]any
	_ = json.Unmarshal(raw, &said)
	return response.StatusCode, said
}

// sending is a send of Nora's, with `change` made to it.
func sending(id string, change ...func(map[string]any)) string {
	op := map[string]any{"id": id, "kind": "send", "subject": room, "text": "hello there", "direct": false,
		"authority": map[string]any{"kind": "work", "id": "w-1", "generation": 7}}
	for _, f := range change {
		f(op)
	}
	raw, err := json.Marshal(op)
	if err != nil {
		panic(err)
	}
	return string(raw)
}

func with(name string, value any) func(map[string]any) {
	return func(op map[string]any) { op[name] = value }
}

func reacting(id, emoji string) string {
	return sending(id, func(op map[string]any) {
		delete(op, "text")
		op["kind"], op["subject"], op["room"], op["emoji"] = "react", "mid.$theirs", room, emoji
		op["account"], op["sent_at"] = "100000000000002", "2026-12-24T10:00:00Z"
	})
}

func (w *world) submit(t *testing.T, body string) (string, map[string]any) {
	t.Helper()
	_, said := w.ask(t, "nora", http.MethodPost, "/v1/platform/operations", body)
	outcome, _ := said["outcome"].(string)
	if outcome == "" {
		t.Fatalf("no envelope: %v", said)
	}
	payload, _ := said["payload"].(map[string]any)
	return outcome, payload
}

func attachment(key, name, mime string) map[string]any {
	return map[string]any{"key": key, "name": name, "media_type": mime}
}

// fileKey is a key of Nora's, which has the form of a UUID.
var fileKey = fmt.Sprintf("%08d-%04d-%04d-%04d-%012d", 1, 2, 3, 4, 5)

// lose takes a file out of custody behind the bridge's back.
func (w *world) lose(t *testing.T, key string) {
	t.Helper()
	if err := os.Remove(filepath.Join(w.files, key+".bin")); err != nil {
		t.Fatal(err)
	}
}

func (w *world) hold(t *testing.T, key string, data []byte) {
	t.Helper()
	if _, err := w.part.Custody.Put(key, bytes.NewReader(data), fileMediaType, "", ""); err != nil {
		t.Fatal(err)
	}
}

// --- callers --------------------------------------------------------------------------------------

func TestEachCallerReachesWhatIsItsOwn(t *testing.T) {
	w := newWorld(t)
	const operations, queries = "/v1/platform/operations", "/v1/platform/queries"
	rooms := `{"collection":"rooms","room":"` + room + `"}`
	members := `{"collection":"members","room":"` + room + `"}`
	for _, c := range []struct {
		method, path, body string
		reaches            string // whoever is let in; everybody else is told there is nothing here
	}{
		{"GET", "/v1/contract", "", "nora bridge-projection operator another"},
		{"GET", "/v1/system/health", "", "nora operator another"},
		{"GET", "/v1/system/health/capture", "", "nora operator another"},
		{"GET", "/v1/platform/own-accounts", "", "nora bridge-projection another"},
		{"POST", queries, rooms, "nora bridge-projection another"},
		{"POST", queries, members, "nora another"},
		{"POST", operations, sending("w-1:send:0"), "nora another"},
	} {
		for _, who := range []string{"nora", "bridge-projection", "operator", "another"} {
			status, said := w.ask(t, who, c.method, c.path, c.body)
			if in := strings.Contains(" "+c.reaches+" ", " "+who+" "); in != (status == http.StatusOK) {
				t.Errorf("%s asks %s %s %s: %d %v", who, c.method, c.path, c.body, status, said)
			}
			if status != http.StatusOK && (status != http.StatusNotFound || said["error"] != "not_found") {
				t.Errorf("%s is refused %s with %d %v", who, c.path, status, said)
			}
		}
		if status, said := w.ask(t, "", c.method, c.path, c.body); status != http.StatusUnauthorized || said["error"] != "unauthorized" {
			t.Errorf("a stranger asks %s: %d %v", c.path, status, said)
		}
	}
}

// Two callers may use the same id, and neither learns of the other's act.
func TestAnOperationIsTheCallersOwn(t *testing.T) {
	w := newWorld(t)
	w.ask(t, "another", http.MethodPost, "/v1/platform/operations", sending("same"))
	if _, there := w.ledger.rows["another/same"]; !there {
		t.Fatalf("another caller's row is not kept under its name: %v", w.ledger.rows)
	}
	if _, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/operations/same", ""); said["outcome"] != "nothing_found" {
		t.Errorf("Nora reads another's operation: %v", said)
	}
	// `/` in an id is no way to another's.
	if status, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/operations/another%2Fsame", ""); status != http.StatusBadRequest {
		t.Errorf("Nora reads another's operation by its name: %v", said)
	}
	// A receipt is the bridge's own act.
	w.ledger.rows["receipt"] = &bridge.ActionRow{ActionID: "receipt", OwnerKind: bridge.OwnerEventReceipt, State: bridge.ActionConfirmed}
	if _, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/operations/receipt", ""); said["outcome"] != "nothing_found" {
		t.Errorf("a receipt is told of: %v", said)
	}
}

// In the first seconds after a start nothing can be done, and nothing is written down: whoever asks
// again under the same id has it done then, once. What was done before is told all the same.
func TestAnActIsNotAttemptedWhileTheSessionStarts(t *testing.T) {
	var session *domain.Session
	w := newWorld(t, func(_ *world, now *domain.Session) { session = now })
	send := func(id string) any {
		_, said := w.ask(t, "nora", http.MethodPost, "/v1/platform/operations", sending(id))
		return said["outcome"]
	}
	if got := send("before"); got != "complete" {
		t.Fatalf("signed in: %v", got)
	}
	for name, away := range map[string]domain.Session{
		"starting": {State: domain.StateLoggedOut, Detail: app.DetailStarting}, "no-client": {State: domain.StateAuthenticated},
	} {
		back := *session
		*session = away
		if got := send(name); got != "unavailable" || w.ledger.rows[name] != nil {
			t.Errorf("%s: %v, written down: %v", name, got, w.ledger.rows[name])
		}
		if got := send("before"); got != "complete" {
			t.Errorf("%s: what was done before is told as %v", name, got)
		}
		*session = back
		if first, again := send(name), send(name); first != "complete" || again != "complete" {
			t.Errorf("%s, signed in again: %v, %v", name, first, again)
		}
	}
	if len(w.ledger.acts) != 3 {
		t.Errorf("begun %d times, want each of the three once", len(w.ledger.acts))
	}
}

func TestCallersAreReadFromTheSettings(t *testing.T) {
	setting := map[string]string{RecogniserEnv: recogniserOf(credentialOf("nora"))}
	getenv := func(name string) string { return setting[name] }
	callers, err := CallersFromEnv(getenv)
	if err != nil || !callers.Knows("nora") || callers.Knows("operator") {
		t.Fatalf("callers = %+v, %v", callers, err)
	}
	for name, wrong := range map[string]string{
		"the credential itself": credentialOf("nora"), "another's": setting[RecogniserEnv], "too short": "sha256:ab",
	} {
		setting[OperatorRecogniserEnv] = wrong
		_, err := CallersFromEnv(getenv)
		if err == nil {
			t.Errorf("%s was taken for a recogniser", name)
		} else if strings.Contains(err.Error(), wrong) {
			t.Errorf("%s: the error repeats the value", name)
		}
	}
}

// A bearer of the older addresses that is a caller's credential too would open both.
func TestNoBearerIsACallersCredential(t *testing.T) {
	callers := &Callers{}
	if err := callers.Add(Nora, recogniserOf(credentialOf("nora"))); err != nil {
		t.Fatal(err)
	}
	if err := callers.NoneIs(map[string]string{"ONE": "", "TWO": "another secret"}); err != nil {
		t.Errorf("bearers of their own are refused: %v", err)
	}
	err := callers.NoneIs(map[string]string{"ONE": "another secret", "TWO": credentialOf("nora")})
	if err == nil || !strings.Contains(err.Error(), "TWO") || strings.Contains(err.Error(), credentialOf("nora")) {
		t.Errorf("Nora's credential as a bearer: %v", err)
	}
}

func TestTheRootAnswersAnybodyAndSaysWhyItIsNotReady(t *testing.T) {
	w := newWorld(t)
	for _, path := range []string{"/live", "/ready", "/metrics"} {
		if status, _ := w.ask(t, "", http.MethodGet, path, ""); status != http.StatusOK {
			t.Errorf("GET %s = %d", path, status)
		}
	}
	w = newWorld(t, func(w *world, _ *domain.Session) { w.part.Callers = &Callers{} })
	status, said := w.ask(t, "", http.MethodGet, "/ready", "")
	if reason, _ := said["reason"].(string); status != http.StatusServiceUnavailable || !strings.Contains(reason, RecogniserEnv) {
		t.Errorf("without Nora's recogniser /ready = %d %v", status, said)
	}
	if status, _ := w.ask(t, "", http.MethodGet, "/live", ""); status != http.StatusOK {
		t.Errorf("/live = %d", status)
	}
	if status, _ := w.ask(t, "nora", http.MethodGet, "/v1/platform/own-accounts", ""); status != http.StatusUnauthorized {
		t.Errorf("a bridge that knows nobody answered %d", status)
	}
}

// --- what is told ---------------------------------------------------------------------------------

func TestWhatIsToldOfAChat(t *testing.T) {
	w := newWorld(t, func(w *world, _ *domain.Session) {
		w.chat.thread = domain.Thread{Title: "the group", IsGroup: true, Members: []domain.Member{
			{FBID: "300", IGID: "33", Username: "third"},
			{FBID: "100", IGID: "11", Username: "first", FullName: "First Person"},
			{FBID: "200", IGID: "22"},
		}}
	})
	ask := func(body string) map[string]any {
		_, said := w.ask(t, "nora", http.MethodPost, "/v1/platform/queries", body)
		payload, _ := said["payload"].(map[string]any)
		return payload
	}
	items := func(payload map[string]any) string {
		raw, _ := json.Marshal(payload["items"])
		return string(raw)
	}
	page := ask(`{"collection":"members","room":"` + room + `","limit":2}`)
	want := `[{"accounts":["100"],"bot":null,"id":"100","name":"First Person","names":["First Person","first"]},` +
		`{"accounts":["200"],"bot":null,"id":"200","name":null,"names":[]}]`
	if items(page) != want || page["next_cursor"] == nil {
		t.Errorf("members = %s\nwant %s, and more of them", items(page), want)
	}
	page = ask(`{"collection":"members","room":"` + room + `","limit":2,"cursor":"` + page["next_cursor"].(string) + `"}`)
	if want := `[{"accounts":["300"],"bot":null,"id":"300","name":"third","names":["third"]}]`; items(page) != want || page["next_cursor"] != nil {
		t.Errorf("the rest = %s\nwant %s, and no more", items(page), want)
	}
	page = ask(`{"collection":"rooms","room":"` + room + `"}`)
	if want := `[{"category":null,"id":"` + room + `","name":"the group","server":null,"threads":[]}]`; items(page) != want {
		t.Errorf("rooms = %s\nwant %s", items(page), want)
	}
	_, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/own-accounts", "")
	if want := `[{"accounts":["100000000000001","10000001"],"id":"100000000000001","name":"nora_example"}]`; items(said["payload"].(map[string]any)) != want {
		t.Errorf("own accounts = %v\nwant %s", said["payload"], want)
	}
}

// The identity kept from an earlier sign-in is not told as Nora's while nobody is signed in. A lost
// socket leaves her signed in.
func TestWhoSheIsIsToldOnlyWhileSheIsSignedIn(t *testing.T) {
	for name, is := range map[string]struct {
		change func(*domain.Session)
		want   string
	}{
		"signed in":        {func(*domain.Session) {}, "ok"},
		"the socket broke": {func(now *domain.Session) { now.Connected = false }, "ok"},
		"checkpointed":     {func(now *domain.Session) { now.State = domain.StateCheckpointed }, "unavailable"},
		"signed out":       {func(now *domain.Session) { now.State = domain.StateLoggedOut }, "unavailable"},
		"starting": {func(now *domain.Session) {
			now.State, now.Detail, now.HasClient = domain.StateLoggedOut, app.DetailStarting, false
		}, "unavailable"},
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t, func(_ *world, now *domain.Session) { is.change(now) })
			for _, who := range []string{"nora", "bridge-projection"} {
				_, said := w.ask(t, who, http.MethodGet, "/v1/platform/own-accounts", "")
				if said["outcome"] != is.want || (said["payload"] != nil) != (is.want == "ok") {
					t.Errorf("%s is told %v, want %s", who, said, is.want)
				}
			}
		})
	}
}

// Nora asks who is in a chat and what it is called at the same moment. That is one read of
// Instagram, never two.
func TestOneReadAnswersWhoIsInAChatAndItsName(t *testing.T) {
	w := newWorld(t, func(w *world, _ *domain.Session) { w.chat.slow = make(chan struct{}) })
	var asking sync.WaitGroup
	for _, collection := range []string{"rooms", "members"} {
		asking.Add(1)
		go func() {
			defer asking.Done()
			w.ask(t, "nora", http.MethodPost, "/v1/platform/queries", `{"collection":"`+collection+`","room":"`+room+`"}`)
		}()
	}
	time.Sleep(time.Second) // both have asked by then, also on a slow machine
	close(w.chat.slow)
	asking.Wait()
	if w.chat.reads != 1 {
		t.Errorf("%d reads of Instagram, want 1", w.chat.reads)
	}
}

func TestHealthSaysWhichPartIsWrong(t *testing.T) {
	signedInWith := func(f func(*domain.Session)) domain.Session { s := signedIn; f(&s); return s }
	for name, c := range map[string]struct {
		session domain.Session
		capture string
		young   bool
		unset   bool
		want    string
	}{
		"all is well": {session: signedIn, want: "capture=ok hand-over=ok session=ok sign-in=ok"},
		"starting":    {session: domain.Session{State: domain.StateLoggedOut, Detail: app.DetailStarting}, want: "capture=ok hand-over=ok session=reconnecting sign-in=ok"},
		"signed out":  {session: domain.Session{State: domain.StateLoggedOut}, want: "capture=ok hand-over=ok session=signed_out sign-in=signed_out"},
		"a challenge": {session: domain.Session{State: domain.StateCheckpointed}, want: "capture=ok hand-over=ok session=checkpointed sign-in=checkpointed"},
		"never set up": {session: domain.Session{State: domain.StateLoggedOut}, unset: true, capture: "no_admission_list",
			want: "capture=ok hand-over=ok session=not_set_up sign-in=not_set_up"},
		"never set up, at the start": {session: domain.Session{State: domain.StateLoggedOut, Detail: app.DetailStarting}, unset: true,
			want: "capture=ok hand-over=ok session=not_set_up sign-in=not_set_up"},
		"no client":  {session: signedInWith(func(s *domain.Session) { s.HasClient = false }), want: "capture=ok hand-over=ok session=reconnecting sign-in=ok"},
		"no socket":  {session: signedInWith(func(s *domain.Session) { s.Connected = false }), want: "capture=ok hand-over=ok session=reconnecting sign-in=ok"},
		"no journal": {session: signedIn, capture: "journal_broken", want: "capture=journal_broken hand-over=ok session=ok sign-in=ok"},
		"no socket and no journal": {session: signedInWith(func(s *domain.Session) { s.Connected = false }), capture: "journal_broken",
			want: "capture=journal_broken hand-over=ok session=reconnecting sign-in=ok"},
		"no socket and no admission list": {session: signedInWith(func(s *domain.Session) { s.Connected = false }), capture: "no_admission_list",
			want: "capture=no_admission_list hand-over=ok session=reconnecting sign-in=ok"},
		"the first list is still being written": {session: domain.Session{State: domain.StateLoggedOut, Detail: app.DetailStarting}, capture: "no_admission_list", young: true,
			want: "capture=ok hand-over=ok session=reconnecting sign-in=ok"},
		"no journal right after the start": {session: domain.Session{State: domain.StateLoggedOut, Detail: app.DetailStarting}, capture: "journal_broken", young: true,
			want: "capture=journal_broken hand-over=ok session=reconnecting sign-in=ok"},
		"signed out and no journal": {session: domain.Session{State: domain.StateLoggedOut}, capture: "journal_broken",
			want: "capture=journal_broken hand-over=ok session=signed_out sign-in=signed_out"},
		"signed out and no admission list": {session: domain.Session{State: domain.StateLoggedOut}, capture: "no_admission_list",
			want: "capture=ok hand-over=ok session=signed_out sign-in=signed_out"},
		"nobody is in": {session: signedIn, capture: "no_admission_list", want: "capture=no_admission_list hand-over=ok session=ok sign-in=ok"},
	} {
		w := newWorld(t, func(w *world, now *domain.Session) {
			*now = c.session
			w.part.NotCapturing = func() string { return c.capture }
			w.part.NotSetUp = func() bool { return c.unset }
			if c.young {
				w.part.StartedAt = time.Now()
			}
		})
		_, said := w.ask(t, "operator", http.MethodGet, "/v1/system/health", "")
		got := []string{}
		for _, item := range said["payload"].(map[string]any)["items"].([]any) {
			part := item.(map[string]any)
			state := part["state"].(string)
			if reason, ok := part["reason"].(string); ok {
				state = reason
			}
			got = append(got, part["id"].(string)+"="+state)
		}
		if strings.Join(got, " ") != c.want {
			t.Errorf("%s: %s\nwant %s", name, strings.Join(got, " "), c.want)
		}
	}
}

// --- operations -----------------------------------------------------------------------------------

// What is wrong with a message is found before any of it is sent: once a part went, sending it again
// would send that part twice.
func TestAMessageThatCannotBeSentWholeIsNotSentAtAll(t *testing.T) {
	quote := func(id any) map[string]any {
		return map[string]any{"id": id, "account": "100000000000002", "sent_at": "2026-12-24T10:00:00Z"}
	}
	for name, c := range map[string]struct {
		op     string
		reason string
	}{
		"a file the bridge does not hold": {sending("a", with("attachments", []any{attachment(fileKey, "a.png", "image/png")})), "no_such_file"},
		"a mention of nobody":             {sending("a", with("mentions", []any{map[string]any{"start": 0, "length": 5, "account": "someone"}})), "invalid"},
		"a quote with a broken id":        {sending("a", with("quote", quote("mid.$a b"))), "invalid"},
		"a mention that overlaps another": {sending("a", with("mentions", []any{
			map[string]any{"start": 0, "length": 5, "account": "100000000000002", "handle": "one_example"},
			map[string]any{"start": 3, "length": 5, "account": "100000000000003", "handle": "two_example"}})), "invalid"},
		"a mention at a huge offset": {sending("a", with("mentions", []any{
			map[string]any{"start": math.MaxInt64, "length": math.MaxInt64, "account": "100000000000002", "handle": "one_example"}})), "invalid"},
		"a file with no media type": {sending("a", with("attachments", []any{attachment(fileKey, "a.png", "a picture")})), "invalid"},
		"a room that is none":       {sending("a", with("subject", "someone")), "no_such_room"},
		"nothing":                   {sending("a", with("text", "")), "invalid"},
	} {
		w := newWorld(t)
		outcome, item := w.submit(t, c.op)
		if outcome != "rejected" || item["reason"] != c.reason {
			t.Errorf("%s: %s %v, want rejected for %s", name, outcome, item, c.reason)
		}
		if went := w.chat.went(); len(went) != 0 {
			t.Errorf("%s: %v went out", name, went)
		}
	}
}

// One small request could else make the bridge load the same large file over and over.
func TestTheFilesOfOneMessageAreBounded(t *testing.T) {
	w := newWorld(t)
	w.hold(t, fileKey, make([]byte, bridge.MaxAttachmentBytes/2))
	another := fmt.Sprintf("%08d-%04d-%04d-%04d-%012d", 1, 2, 3, 4, 6)
	w.hold(t, another, []byte("x"))
	half := attachment(fileKey, "a.png", "image/png")
	files := func(files ...any) string { return sending(fmt.Sprint(len(files)), with("attachments", files)) }
	if outcome, item := w.submit(t, files(half, half, attachment(another, "b.png", "image/png"))); outcome != "rejected" || item["reason"] != "files_too_large" {
		t.Errorf("one byte more than may go together: %s %v", outcome, item)
	}
	if status, _ := w.ask(t, "nora", http.MethodPost, "/v1/platform/operations", files(slices.Repeat([]any{half}, 11)...)); status != http.StatusBadRequest {
		t.Errorf("eleven files: %d", status)
	}
	if went := w.chat.went(); len(went) != 0 {
		t.Errorf("%v went out", went)
	}
	if outcome, item := w.submit(t, files(half, half)); outcome != "complete" {
		t.Errorf("as much as may go together: %s %v", outcome, item)
	}
}

func TestAMessageWithItsFilesKeepsEveryId(t *testing.T) {
	w := newWorld(t)
	data := bytes.Repeat([]byte{0x5a}, 1319325)
	w.hold(t, fileKey, data)
	op := sending("w-1:send:0",
		with("attachments", []any{attachment(fileKey, "made.mp3", "audio/mpeg")}),
		with("quote", map[string]any{"id": "mid.$theirs", "account": "100000000000002", "sent_at": "2026-12-24T10:00:00Z"}))
	for range 2 { // and once more, for whoever did not hear the answer
		outcome, item := w.submit(t, op)
		if outcome != "complete" || fmt.Sprint(item["messages"]) != "[mid.$text mid.$media]" ||
			item["sent_at"] != "2023-11-14T22:13:20.123000Z" {
			t.Fatalf("%s %v", outcome, item)
		}
	}
	if went := w.chat.went(); fmt.Sprint(went) != "[text hello there media made.mp3]" {
		t.Errorf("went out: %v", went)
	}
	if up := w.chat.uploads[0]; !bytes.Equal(up.Data, data) || up.MimeType != "audio/mpeg" {
		t.Error("the file did not reach Instagram as it was given")
	}
	if fmt.Sprint(w.chat.replies) != "[mid.$theirs mid.$theirs]" {
		t.Errorf("replies to %v", w.chat.replies)
	}
}

// How an act ends says whether Instagram may have done it.
func TestHowAnActEnds(t *testing.T) {
	cause := errors.New("some words of Instagram's")
	file := with("attachments", []any{attachment(fileKey, "a.png", "image/png")})
	for name, c := range map[string]struct {
		op      string
		errs    map[int]error
		lookup  error
		silent  bool
		outcome string
		reason  any
	}{
		"done":                             {op: sending("a"), outcome: "complete"},
		"refused":                          {op: sending("a"), errs: map[int]error{0: domain.Classify(domain.ErrUpstreamRejected, cause)}, outcome: "rejected", reason: "upstream"},
		"signed out meanwhile":             {op: sending("a"), errs: map[int]error{0: domain.Classify(domain.ErrNeedsHuman, cause)}, outcome: "rejected", reason: "checkpoint"},
		"accepted without an id, or lost":  {op: sending("a"), errs: map[int]error{0: cause}, outcome: "uncertain"},
		"no answer in time":                {op: sending("a"), errs: map[int]error{0: context.DeadlineExceeded}, outcome: "uncertain"},
		"the words went, the file did not": {op: sending("a", file), errs: map[int]error{1: domain.Classify(domain.ErrUpstreamRejected, cause)}, outcome: "uncertain"},
		"the chat could not be looked up":  {op: sending("a"), lookup: cause, outcome: "rejected", reason: "unavailable"},
		"a reaction":                       {op: reacting("a", "👍"), outcome: "complete"},
		"a reaction not shown":             {op: reacting("a", "👍"), silent: true, outcome: "uncertain"},
		"typing":                           {op: sending("a", func(op map[string]any) { delete(op, "text"); op["kind"] = "show_typing" }), outcome: "complete"},
	} {
		w := newWorld(t, func(w *world, _ *domain.Session) {
			w.chat.errs, w.chat.lookup, w.chat.silent = c.errs, c.lookup, c.silent
		})
		w.hold(t, fileKey, []byte("x"))
		outcome, item := w.submit(t, c.op)
		if outcome != c.outcome || (item != nil && item["reason"] != c.reason) {
			t.Errorf("%s: %s %v, want %s for %v", name, outcome, item, c.outcome, c.reason)
		}
		before := len(w.chat.went())
		if again, _ := w.submit(t, c.op); again != c.outcome {
			t.Errorf("%s: sent again it is %s", name, again)
		}
		if after := len(w.chat.went()); after != before {
			t.Errorf("%s: sent again it was done again", name)
		}
	}
}

// Whatever a repeated request was refused with, the first may have been carried out.
func TestARefusalOfARepeatedRequestIsUncertain(t *testing.T) {
	for _, kind := range domain.Kinds {
		refusal := domain.Classify(kind, errors.New("refused"))
		for _, c := range []struct {
			err  error
			want string
		}{{refusal, "rejected"}, {errors.Join(refusal, domain.ErrRepeated), "uncertain"}} {
			w := newWorld(t, func(w *world, _ *domain.Session) { w.chat.errs = map[int]error{0: c.err} })
			outcome, _ := w.submit(t, sending("a"))
			if outcome != c.want && (outcome != "unsupported" || !errors.Is(kind, domain.ErrUnsupported)) {
				t.Errorf("%v: %s, want %s", c.err, outcome, c.want)
			}
		}
	}
}

// Whatever Instagram did, an end that could not be written down is not known, and is not repeated.
func TestAnEndThatIsNotWrittenDownIsUncertain(t *testing.T) {
	w := newWorld(t, func(w *world, _ *domain.Session) { w.ledger.finishErr = errors.New("the database left") })
	for range 2 {
		if outcome, _ := w.submit(t, sending("a")); outcome != "uncertain" {
			t.Errorf("outcome = %s", outcome)
		}
	}
	if went := w.chat.went(); len(went) != 1 {
		t.Errorf("went out: %v", went)
	}
}

func TestNothingIsDoneThatIsNotWrittenDown(t *testing.T) {
	for name, change := range map[string]func(*world, *domain.Session){
		"no ledger":            func(w *world, _ *domain.Session) { w.part.Store = nil },
		"a ledger that is out": func(w *world, _ *domain.Session) { w.ledger.beginErr = errors.New("the database left") },
	} {
		w := newWorld(t, change)
		if outcome, _ := w.submit(t, sending("a")); outcome != "unavailable" {
			t.Errorf("%s: %s", name, outcome)
		}
		if went := w.chat.went(); len(went) != 0 {
			t.Errorf("%s: %v went out", name, went)
		}
	}
	w := newWorld(t, func(w *world, _ *domain.Session) { w.ledger.deny = true })
	if outcome, item := w.submit(t, sending("a")); outcome != "denied" || item["reason"] != "not_authorised" || len(w.chat.went()) != 0 {
		t.Errorf("without authority: %s %v", outcome, item)
	}
}

// The first is still being done when the second comes: it is pending, and done once.
func TestTheSameOperationAtTheSameTimeIsDoneOnce(t *testing.T) {
	w := newWorld(t, func(w *world, _ *domain.Session) { w.chat.slow = make(chan struct{}) })
	const many = 8
	outcomes := make(chan string, many)
	for range many {
		go func() {
			outcome, _ := w.submit(t, sending("a"))
			outcomes <- outcome
		}()
	}
	for range many - 1 { // all but the one that does it
		if outcome := <-outcomes; outcome != "pending" {
			t.Errorf("outcome = %s", outcome)
		}
	}
	if _, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/operations/a", ""); said["payload"].(map[string]any)["outcome"] != "pending" {
		t.Errorf("read back meanwhile: %v", said)
	}
	close(w.chat.slow)
	if outcome := <-outcomes; outcome != "complete" {
		t.Errorf("outcome = %s", outcome)
	}
	if went := w.chat.went(); len(went) != 1 {
		t.Errorf("went out: %v", went)
	}
}

// The second of two at once waits until the first is written down, or it would find nothing and do it
// too. It waits no longer than whoever sent it.
func TestTheSecondWaitsUntilTheFirstIsWrittenDown(t *testing.T) {
	var now begun
	first, ok := now.enter(t.Context(), "a")
	if !ok || !first.first {
		t.Fatal("the first was not let in")
	}
	leaving, leave := context.WithTimeout(t.Context(), 20*time.Millisecond)
	defer leave()
	if _, ok := now.enter(leaving, "a"); ok {
		t.Fatal("the second was let in before the first was written down")
	}
	second := make(chan *entry)
	go func() {
		mine, _ := now.enter(t.Context(), "a")
		second <- mine
	}()
	select {
	case <-second:
		t.Fatal("the second did not wait")
	case <-time.After(50 * time.Millisecond):
	}
	first.written()
	if mine := <-second; mine == nil || mine.first {
		t.Fatalf("the second is told it is the first: %+v", mine)
	}
	first.leave()
	if third, _ := now.enter(t.Context(), "a"); !third.first {
		t.Fatal("nobody does it any more, and a third is not let in as the first")
	}
}

// Of a field that stands twice, the one that was checked is the one that is done, with nothing of the
// other left in it.
func TestADoubledFieldIsDoneAsItWasChecked(t *testing.T) {
	w := newWorld(t)
	mention := func(more map[string]any) string {
		one := map[string]any{"start": 0, "length": 5, "account": "100000000000002"}
		maps.Copy(one, more)
		raw, _ := json.Marshal([]any{one})
		return string(raw)
	}
	body := strings.TrimSuffix(sending("a"), "}") + `,"mentions":` + mention(map[string]any{"handle": "one_example"}) +
		`,"mentions":` + mention(nil) + "}"
	if outcome, _ := w.submit(t, body); outcome != "complete" {
		t.Fatalf("outcome = %s", outcome)
	}
	if went := w.chat.went(); !slices.Equal(went, []string{"text hello there"}) {
		t.Errorf("went out: %v", went)
	}
}

// A file whose bytes are no longer those that were taken in is neither read nor sent.
func TestAFileThatChangedIsNotGivenOut(t *testing.T) {
	w := newWorld(t)
	w.hold(t, fileKey, []byte("one"))
	if err := os.WriteFile(filepath.Join(w.files, fileKey+".bin"), []byte("two"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, state := w.part.held(fileKey); state != "unavailable" {
		t.Errorf("held: %s", state)
	}
	if status, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/blobs/"+fileKey, ""); status != http.StatusServiceUnavailable {
		t.Errorf("read: %d %v", status, said)
	}
	outcome, item := w.submit(t, sending("a", with("attachments", []any{attachment(fileKey, "1.png", "image/png")})))
	if outcome != "rejected" || item["reason"] != "no_such_file" || len(w.chat.went()) != 0 {
		t.Errorf("sent: %s %v %v", outcome, item, w.chat.went())
	}
}

// Whoever asked may leave, whatever the bridge is at: the act goes on and is written down, and
// until then it reads back as pending.
func TestAnActGoesOnWithoutWhoeverAskedForIt(t *testing.T) {
	for name, holdUp := range map[string]func(*world, chan struct{}){
		"while it is written down": func(w *world, slow chan struct{}) { w.ledger.slow = slow },
		"while instagram does it":  func(w *world, slow chan struct{}) { w.chat.slow = slow },
	} {
		t.Run(name, func(t *testing.T) {
			slow := make(chan struct{})
			w := newWorld(t, func(w *world, _ *domain.Session) { holdUp(w, slow) })
			ctx, leave := context.WithTimeout(t.Context(), time.Second)
			defer leave()
			request, _ := http.NewRequestWithContext(ctx, http.MethodPost, w.url+"/v1/platform/operations", strings.NewReader(sending("a")))
			request.Header.Set("Authorization", "Bearer "+credentialOf("nora"))
			if _, err := http.DefaultClient.Do(request); err == nil {
				t.Fatal("it was answered before it was done")
			}
			became := func() any {
				_, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/operations/a", "")
				payload, _ := said["payload"].(map[string]any)
				return payload["outcome"]
			}
			time.Sleep(50 * time.Millisecond) // the server learns that its caller left
			if is := became(); w.ledger.slow == nil && is != "pending" {
				t.Errorf("before its end it is %v", is)
			}
			close(slow)
			for deadline := time.Now().Add(20 * time.Second); became() != "complete"; time.Sleep(5 * time.Millisecond) {
				if time.Now().After(deadline) {
					t.Fatalf("read back: %v", became())
				}
			}
			if went := w.chat.went(); len(went) != 1 {
				t.Errorf("went out: %v", went)
			}
		})
	}
}

func TestWhatInstagramDoesNotDo(t *testing.T) {
	w := newWorld(t)
	unsupported := []string{}
	for _, kind := range []string{"send", "react", "show_typing", "edit", "withdraw", "poll", "vote", "operate", "relink"} {
		if !contract.offers(kind) {
			unsupported = append(unsupported, kind)
		}
	}
	if fmt.Sprint(unsupported) != "[edit withdraw poll vote operate relink]" {
		t.Errorf("unsupported = %v", unsupported)
	}
	outcome, item := w.submit(t, sending("a", func(op map[string]any) {
		op["kind"], op["subject"], op["room"], op["sent_at"] = "edit", "mid.$ours", room, "2026-12-24T10:00:00Z"
	}))
	if outcome != "unsupported" || item != nil || len(w.ledger.rows) != 0 {
		t.Errorf("an edit: %s %v, rows %v", outcome, item, w.ledger.rows)
	}
}

// Instagram plays a GIF, which its library uploads as one, and has no word for a video that is an
// animation: such a video would arrive as an ordinary one.
func TestAnAnimationIsAGIFAndNeverAMarkedVideo(t *testing.T) {
	w := newWorld(t)
	w.hold(t, fileKey, []byte("GIF89a"))
	marked := attachment(fileKey, "a.mp4", "video/mp4")
	marked["animated"] = true
	outcome, _ := w.submit(t, sending("a", with("attachments", []any{marked})))
	if outcome != "unsupported" || len(w.chat.went()) != 0 {
		t.Errorf("a marked video: %s, sent %v", outcome, w.chat.went())
	}
	outcome, _ = w.submit(t, sending("b", with("attachments", []any{attachment(fileKey, "a.gif", "image/gif")})))
	if outcome != "complete" || len(w.chat.uploads) != 1 ||
		w.chat.uploads[0].MimeType != "image/gif" || string(w.chat.uploads[0].Data) != "GIF89a" {
		t.Errorf("a GIF: %s, uploads %+v", outcome, w.chat.uploads)
	}
}

// --- the row's words ------------------------------------------------------------------------------

// An act recorded before this contract and sent again now is still the same act: its request reads
// as it always did (nora/platform/bridge/operations.py writes the same).
func TestARowKeepsTheWordsItAlwaysHad(t *testing.T) {
	w := newWorld(t)
	w.hold(t, fileKey, []byte("x"))
	w.submit(t, sending("a", with("direct", true), with("thread", nil),
		with("mentions", []any{map[string]any{"start": 0, "length": 5, "account": "100000000000002", "handle": "first"}}),
		with("attachments", []any{attachment(fileKey, "a.png", "image/png")}),
		with("quote", map[string]any{"id": "mid.$theirs", "account": "100000000000002", "sent_at": "2023-11-14T22:13:20.123Z"})))
	w.submit(t, reacting("b", "👍"))
	want := map[string]string{
		"a": `{"attachments":[{"file_name":"a.png","key":"` + fileKey + `","media_type":"image/png"}],` +
			`"mentions":[{"handle":"first","length":5,"recipient":"100000000000002","start":0}],"preview":null,` +
			`"quote":{"author_id":"100000000000002","platform_message_id":"mid.$theirs","ts":1700000000123},` +
			`"styles":[],"target":{"id":"` + room + `","kind":"dm","thread":""},"text":"hello there"}`,
		"b": `{"emoji":"👍","remove":false,"target":{"id":"` + room + `","kind":"group","thread":""},` +
			`"to_author":"100000000000002","to_message_id":"mid.$theirs","to_timestamp":1798106400000}`,
	}
	for id, words := range want {
		if row := w.ledger.rows[id]; row == nil || string(row.Request) != words {
			t.Errorf("%s: %+v\nwant %s", id, row, words)
		}
	}
}

// --- files ----------------------------------------------------------------------------------------

func digestOf(data string) string {
	sum := sha256.Sum256([]byte(data))
	return "sha-256=:" + base64.StdEncoding.EncodeToString(sum[:]) + ":"
}

func TestAKeyNamesOneFileForGood(t *testing.T) {
	w := newWorld(t)
	path := "/v1/platform/blobs/" + fileKey
	for _, c := range []struct {
		path, data, digest string
		status             int
		said               string
	}{
		{path, "the file", digestOf("another"), http.StatusBadRequest, "digest_mismatch"},
		{path, "the file", "", http.StatusBadRequest, "bad_request"},
		{"/v1/platform/blobs/a-name", "the file", digestOf("the file"), http.StatusBadRequest, "bad_request"},
		{path, "the file", digestOf("the file"), http.StatusOK, ""},
		{path, "the file", digestOf("the file"), http.StatusOK, ""},
		{path, "another", digestOf("another"), http.StatusConflict, "key_taken"},
	} {
		status, said := w.ask(t, "nora", http.MethodPut, c.path, c.data, "Content-Digest", c.digest)
		if status != c.status || (c.said != "" && said["error"] != c.said) {
			t.Errorf("PUT %q as %q: %d %v, want %d %s", c.data, c.digest, status, said, c.status, c.said)
		}
	}
	if data, state := w.part.held(fileKey); state != "ok" || string(data) != "the file" {
		t.Errorf("held: %s %q", state, data)
	}
	if status, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/blobs/nothing", ""); status != http.StatusNotFound || said["outcome"] != "nothing_found" {
		t.Errorf("a file nobody sent: %d %v", status, said)
	}
}

// --- the document ---------------------------------------------------------------------------------

// The bodies are held to the document by the words this program knows. A word it does not know would
// be passed over in silence, so the document may not use one.
func TestEveryWordOfTheRequestSchemasIsKnown(t *testing.T) {
	known := []string{"$ref", "anyOf", "const", "enum", "type", "minimum", "maximum", "minLength", "maxLength",
		"pattern", "format", "minItems", "maxItems", "items", "properties", "required", "additionalProperties",
		// said for a reader, and hold nothing
		"title", "description", "default", "discriminator"}
	var walk func(at string, schema object)
	seen := map[string]bool{}
	walk = func(at string, schema object) {
		for word, value := range schema {
			if !slices.Contains(known, word) && !strings.HasPrefix(word, "x-") {
				t.Errorf("%s uses %q", at, word)
			}
			switch word {
			case "$ref":
				if name := strings.TrimPrefix(value.(string), "#/components/schemas/"); !seen[name] {
					seen[name] = true
					next, ok := contract.schemas[name].(object)
					if !ok {
						t.Fatalf("%s names %q, which is not there", at, name)
					}
					walk(name, next)
				}
			case "anyOf":
				for _, form := range value.([]any) {
					walk(at, form.(object))
				}
			case "items":
				walk(at, value.(object))
			case "additionalProperties":
				if inner, ok := value.(object); ok {
					walk(at, inner)
				} else if value != false {
					t.Errorf("%s allows any field", at)
				}
			case "properties":
				for name, field := range value.(object) {
					walk(at+"."+name, field.(object))
				}
			case "format":
				if value != "date-time" {
					t.Errorf("%s has the format %v", at, value)
				}
			}
		}
	}
	bodies := []string{"platform_rooms.query", "platform_members.query", "platform_activity.query"}
	for _, kind := range []string{"send", "react", "show_typing", "edit", "withdraw", "poll", "vote", "operate", "relink"} {
		bodies = append(bodies, "platform_operations."+kind)
	}
	for _, name := range bodies {
		schema, ok := contract.schemas[name].(object)
		if !ok {
			t.Fatalf("the document has no %q", name)
		}
		walk(name, schema)
	}
}

// --- what is left behind --------------------------------------------------------------------------

func TestNothingAnybodyWroteReachesALog(t *testing.T) {
	var log bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&log, &slog.HandlerOptions{Level: slog.LevelDebug})))
	t.Cleanup(func() { slog.SetDefault(previous) })
	const secret = "words-nobody-may-see-7c21"
	spans := recordServerSpans(t)
	for _, broken := range []error{nil, errors.New(secret), domain.Classify(domain.ErrUpstreamRejected, errors.New(secret))} {
		w := newWorld(t, func(w *world, _ *domain.Session) {
			w.chat.errs, w.chat.lookup = map[int]error{0: broken}, broken
			w.ledger.finishErr = broken
			w.chat.thread = domain.Thread{Title: secret, Members: []domain.Member{{FBID: "1", FullName: secret}}}
		})
		w.submit(t, sending("a", with("text", secret)))
		w.ask(t, "nora", http.MethodPost, "/v1/platform/operations", `{"kind":"`+secret+`"`)
		w.ask(t, "nora", http.MethodPost, "/v1/platform/queries", `{"collection":"members","room":"`+room+`"}`)
		w.ask(t, "nora", http.MethodGet, "/v1/platform/blobs/"+secret, "")
		_, said := w.ask(t, "nora", http.MethodGet, "/v1/platform/operations/a", "")
		if raw, _ := json.Marshal(said); strings.Contains(string(raw), secret) {
			t.Errorf("the record repeats it: %s", raw)
		}
		if strings.Contains(w.part.Metrics.Render(), secret) {
			t.Error("a metric repeats it")
		}
	}
	if strings.Contains(log.String(), secret) {
		t.Errorf("a log line repeats it: %s", log.String())
	}
	for _, span := range spans.Ended() {
		if strings.Contains(fmt.Sprint(span.Name(), span.Attributes(), span.Events(), span.Status()), secret) {
			t.Errorf("the span %s repeats it", span.Name())
		}
	}
}

// An id Instagram takes in any room is good only in the room Nora has the message in. A message she
// has nowhere is an old one, and goes on.
func TestAMessageIsNamedOnlyInItsOwnRoom(t *testing.T) {
	quoting := sending("a", with("quote", map[string]any{
		"id": "mid.$theirs", "account": "100000000000002", "sent_at": "2026-12-24T10:00:00Z"}))
	for name, op := range map[string]string{"a quote": quoting, "a reaction": reacting("a", "👍")} {
		for _, c := range []struct {
			rooms   map[string]string
			findErr error
			outcome string
			reason  any
			went    int
		}{
			{map[string]string{"mid.$theirs": room}, nil, "complete", nil, 1},
			{map[string]string{"mid.$theirs": "100000000000099"}, nil, "rejected", "other_room", 0},
			{nil, nil, "complete", nil, 1},
			{nil, errors.New("no database"), "rejected", "unavailable", 0},
		} {
			w := newWorld(t, func(w *world, _ *domain.Session) { w.ledger.rooms, w.ledger.findErr = c.rooms, c.findErr })
			outcome, item := w.submit(t, op)
			if went := w.chat.went(); outcome != c.outcome || item["reason"] != c.reason || len(went) != c.went {
				t.Errorf("%s of a message in %v: %s %v, went out: %v", name, c.rooms, outcome, item["reason"], went)
			}
		}
	}
}

// All files are looked at first, and each is loaded only when its turn comes: they are never all in
// memory. One that went meanwhile leaves the message partly sent.
func TestAFileIsLoadedWhenItsTurnComes(t *testing.T) {
	w := newWorld(t, func(w *world, _ *domain.Session) { w.chat.slow = make(chan struct{}) })
	second := strings.Replace(fileKey, "00000001", "00000002", 1)
	w.hold(t, fileKey, []byte("one"))
	w.hold(t, second, []byte("two"))
	done := make(chan map[string]any)
	go func() {
		_, said := w.ask(t, "nora", http.MethodPost, "/v1/platform/operations", sending("a", with("text", ""),
			with("attachments", []any{attachment(fileKey, "1.png", "image/png"), attachment(second, "2.png", "image/png")})))
		done <- said
	}()
	for w.chat.waiting.Load() == 0 { // until the first is on its way
		time.Sleep(5 * time.Millisecond)
	}
	w.lose(t, second)
	close(w.chat.slow)
	if said := <-done; said["outcome"] != "uncertain" {
		t.Errorf("it is told as %v", said)
	}
	if went := w.chat.went(); !slices.Equal(went, []string{"media 1.png"}) {
		t.Errorf("went out: %v", went)
	}
}

// Whoever has no credential writes nothing into a trace, and nobody's path stands in one.
func TestATraceHoldsNoPathOfACallers(t *testing.T) {
	spans := recordServerSpans(t)
	w := newWorld(t)
	const trace, secret = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01", "words-in-a-path"
	paths := []string{"/v1/" + secret, "/v1/platform/operations/" + secret, "/v1/platform/x/../" + secret}
	for _, path := range paths {
		if status, _ := w.ask(t, "", http.MethodGet, path, "", "traceparent", trace); status != http.StatusUnauthorized {
			t.Errorf("%s without a credential: %d", path, status)
		}
	}
	if ended := spans.Ended(); len(ended) != 0 {
		t.Errorf("a caller nobody knows is in %d spans", len(ended))
	}
	for _, path := range paths {
		w.ask(t, "nora", http.MethodGet, path, "", "traceparent", trace)
	}
	if len(spans.Ended()) == 0 {
		t.Error("Nora's requests are in no span")
	}
	for _, span := range spans.Ended() {
		if said := fmt.Sprint(span.Name(), span.Attributes(), span.Events(), span.Status()); strings.Contains(said, secret) {
			t.Errorf("a span has the path: %s", said)
		}
	}
}

// An act runs in its caller's trace; a header that is none makes no failure.
func TestAnActRunsInItsCallersTrace(t *testing.T) {
	spans := recordServerSpans(t)
	w := newWorld(t)
	const theirs = "4bf92f3577b34da6a3ce929d0e0e4736"
	for i, parent := range []string{"00-" + theirs + "-00f067aa0ba902b7-01", "", "garbage",
		"00-00000000000000000000000000000000-0000000000000000-01"} {
		status, _ := w.ask(t, "nora", http.MethodPost, "/v1/platform/operations", sending(fmt.Sprint("a", i)), "traceparent", parent)
		if status != http.StatusOK {
			t.Errorf("traceparent %q: %d", parent, status)
		}
	}
	traces := map[string]sdktrace.ReadOnlySpan{}
	for _, span := range spans.Ended() {
		if span.Name() == "queue.deliver" {
			traces[span.SpanContext().TraceID().String()] = span
		}
	}
	if len(traces) != 4 || traces[theirs] == nil {
		t.Errorf("4 acts ran in the traces %v", traces)
	}
}

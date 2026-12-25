package httptransport

// The social addresses over fake ports: one status and one envelope for each kind of error on EVERY
// route, malformed requests before the session gate, and the addresses that are gone. The whole
// path over the real gateway is in cmd/instagram-bridge.

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
)

type fakeSession struct{ snap domain.Session }

func (f fakeSession) Snapshot() domain.Session { return f.snap }

// failingPorts answers every call with one error.
type failingPorts struct{ err error }

func (f failingPorts) ResolveThread(_ context.Context, short domain.ThreadFBID) (domain.ThreadRef, error) {
	return domain.ThreadRef{}, f.err
}
func (f failingPorts) SendText(context.Context, domain.ThreadRef, string, []domain.Mention, string) (domain.Sent, error) {
	return domain.Sent{}, f.err
}
func (f failingPorts) SendMedia(context.Context, domain.ThreadRef, domain.Upload, string) (domain.Sent, error) {
	return domain.Sent{}, f.err
}
func (f failingPorts) React(context.Context, domain.ThreadRef, string, string, bool) (bool, error) {
	return false, f.err
}
func (f failingPorts) Typing(context.Context, domain.ThreadRef, bool) error { return f.err }
func (f failingPorts) Unsend(context.Context, domain.ThreadRef, string) (bool, error) {
	return false, f.err
}
func (f failingPorts) Members(context.Context, domain.ThreadRef) (domain.Thread, error) {
	return domain.Thread{}, f.err
}
func (f failingPorts) Account(context.Context, domain.IGID) (domain.Account, error) {
	return domain.Account{}, f.err
}
func (f failingPorts) SocialProfile(context.Context, domain.IGID) domain.SocialRead {
	return domain.SocialRead{Err: f.err}
}
func (f failingPorts) Story(context.Context, domain.IGID) (domain.Story, error) {
	return domain.Story{}, f.err
}
func (f failingPorts) Items(context.Context, domain.IGID, domain.Username, string) (domain.TimelinePage, error) {
	return domain.TimelinePage{}, f.err
}
func (f failingPorts) SearchAccounts(context.Context, string) ([]domain.AccountSummary, error) {
	return nil, f.err
}
func (f failingPorts) Post(context.Context, domain.Shortcode) (domain.Post, error) {
	return domain.Post{}, f.err
}
func (f failingPorts) Mentions(context.Context) ([]domain.CommentMention, map[int]int, error) {
	return nil, nil, f.err
}

// okPorts answers every social read successfully and COUNTS the calls, so a
// test can prove a request was refused before any use case reached a port.
type okPorts struct {
	failingPorts
	mu    sync.Mutex
	calls int
}

func (p *okPorts) hit() { p.mu.Lock(); p.calls++; p.mu.Unlock() }

func (p *okPorts) Account(_ context.Context, igid domain.IGID) (domain.Account, error) {
	p.hit()
	return domain.Account{IGID: igid.String(), Username: "example_friend"}, nil
}
func (p *okPorts) SocialProfile(context.Context, domain.IGID) domain.SocialRead {
	return domain.SocialRead{Sent: true, Status: 200, Profile: &domain.SocialProfile{}}
}
func (p *okPorts) Story(_ context.Context, igid domain.IGID) (domain.Story, error) {
	p.hit()
	return domain.Story{IGID: igid.String()}, nil
}
func (p *okPorts) Items(context.Context, domain.IGID, domain.Username, string) (domain.TimelinePage, error) {
	p.hit()
	return domain.TimelinePage{}, nil
}
func (p *okPorts) SearchAccounts(context.Context, string) ([]domain.AccountSummary, error) {
	p.hit()
	return nil, nil
}
func (p *okPorts) Post(context.Context, domain.Shortcode) (domain.Post, error) {
	p.hit()
	return domain.Post{}, nil
}
func (p *okPorts) Mentions(context.Context) ([]domain.CommentMention, map[int]int, error) {
	p.hit()
	return nil, nil, nil
}

func handler(snap domain.Session, err error) http.Handler {
	p := failingPorts{err: err}
	return New(app.New(fakeSession{snap}, p, p), bridge.NewMetrics(), time.Now()).Routes()
}

func handlerOver(snap domain.Session, messaging app.Messaging, social app.Social) http.Handler {
	return New(app.New(fakeSession{snap}, messaging, social), bridge.NewMetrics(), time.Now()).Routes()
}

var authenticated = domain.Session{State: domain.StateAuthenticated, Connected: true, HasClient: true}

func get(h http.Handler, path string) *httptest.ResponseRecorder {
	return do(h, http.MethodGet, path, "")
}

func do(h http.Handler, method, path, payload string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	var body *strings.Reader
	if payload != "" {
		body = strings.NewReader(payload)
	} else {
		body = strings.NewReader("")
	}
	h.ServeHTTP(rec, httptest.NewRequest(method, path, body))
	return rec
}

func bodyOf(t *testing.T, rec *httptest.ResponseRecorder) map[string]any {
	t.Helper()
	var out map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil {
		t.Fatalf("body is not JSON: %v (%s)", err, rec.Body.String())
	}
	return out
}

const room = "100000000000042"

// routeCall is one request to one route, well formed in every way, so the
// only thing that can make it fail is what the test arranges.
type routeCall struct {
	name, method, path, payload string
}

// everyRoute is each route that reads Instagram without a guard of its own, with
// a well-formed request.
var everyRoute = []routeCall{
	{"account", http.MethodGet, "/accounts/10000001", ""},
	{"story", http.MethodGet, "/accounts/10000001/story", ""},
	{"items", http.MethodGet, "/accounts/10000001/items", ""},
}

// ONE status and ONE envelope per kind, on EVERY route. This is what the
// adapter's retry decision reads: 409 must never collapse into 503, 503 must
// never be claimed for a failure nobody has a name for, and ErrUpstreamRejected
// is 502 on the old routes too now (it was 500 under the legacy table).
func TestEveryDomainKindMapsToItsOneStatusOnEveryRoute(t *testing.T) {
	cause := errors.New("what the gateway said")
	for _, tc := range []struct {
		err  error
		want int
		code string
	}{
		{domain.Classify(domain.ErrInvalidID, cause), http.StatusBadRequest, "invalid_id"},
		{domain.Classify(domain.ErrNotFound, cause), http.StatusNotFound, "not_found"},
		{domain.Classify(domain.ErrNeedsHuman, cause), http.StatusConflict, "needs_human"},
		{domain.Classify(domain.ErrTooLarge, cause), http.StatusRequestEntityTooLarge, "too_large"},
		{domain.Classify(domain.ErrUnavailable, cause), http.StatusServiceUnavailable, "unavailable"},
		{domain.Classify(domain.ErrUpstreamRejected, cause), http.StatusBadGateway, "upstream_rejected"},
		{domain.Classify(domain.ErrUnsupported, cause), http.StatusNotImplemented, "unsupported"},
		// A refinement keeps its parent's status and its own code.
		{domain.Classify(domain.ErrStaleQuery, cause), http.StatusNotImplemented, "stale_query"},
		// Fail closed: no kind is 500, never 503.
		{cause, http.StatusInternalServerError, "internal"},
	} {
		h := handler(authenticated, tc.err)
		for _, rc := range everyRoute {
			rec := do(h, rc.method, rc.path, rc.payload)
			if rec.Code != tc.want {
				t.Errorf("%s, kind %v: answered %d, want %d", rc.name, domain.KindOf(tc.err), rec.Code, tc.want)
				continue
			}
			b := bodyOf(t, rec)
			if _, has := b["ok"]; has {
				t.Errorf("%s: a failure still carries the old `ok` field: %v", rc.name, b)
			}
			env, _ := b["error"].(map[string]any)
			if env["code"] != tc.code || env["message"] != "what the gateway said" {
				t.Errorf("%s, kind %v: envelope = %v, want {code:%s, message:<the gateway's text>}",
					rc.name, domain.KindOf(tc.err), b, tc.code)
			}
		}
	}
}

// The session gate answers 409 `needs_human`, the message naming the state
// and its detail: what the caller needs is which human action is due.
func TestTheSessionGateAnswersWithTheStateOnEveryRoute(t *testing.T) {
	h := handler(domain.Session{State: domain.StateCheckpointed, Detail: "challenge required"}, nil)
	for _, rc := range everyRoute {
		rec := do(h, rc.method, rc.path, rc.payload)
		if rec.Code != http.StatusConflict {
			t.Errorf("%s: answered %d, want 409", rc.name, rec.Code)
			continue
		}
		env, _ := bodyOf(t, rec)["error"].(map[string]any)
		if env["code"] != "needs_human" || env["message"] != "checkpointed: challenge required" {
			t.Errorf("%s: envelope = %v", rc.name, env)
		}
	}
}

// Request validation belongs to the handler and runs BEFORE any use case, so
// a malformed request is 400 whatever the session's state: checkpointed here,
// on purpose. Before bridge.md the session gate answered 409 first on these routes.
func TestMalformedRequestsAre400BeforeTheSessionGate(t *testing.T) {
	for _, rc := range []routeCall{
		{"account, a username", http.MethodGet, "/accounts/not_a_number", ""},
		{"account, zero", http.MethodGet, "/accounts/0", ""},
		{"story, a username", http.MethodGet, "/accounts/not_a_number/story", ""},
	} {
		for _, state := range []domain.SessionState{domain.StateAuthenticated, domain.StateCheckpointed} {
			p := &okPorts{}
			h := handlerOver(domain.Session{State: state, Detail: "captcha", Connected: true, HasClient: true}, p, p)
			rec := do(h, rc.method, rc.path, rc.payload)
			if rec.Code != http.StatusBadRequest {
				t.Errorf("%s (session %s): answered %d, want 400: %s", rc.name, state, rec.Code, rec.Body.String())
				continue
			}
			env, _ := bodyOf(t, rec)["error"].(map[string]any)
			if env["code"] != "invalid_id" || env["message"] == "" {
				t.Errorf("%s: envelope = %v", rc.name, env)
			}
			if p.calls != 0 {
				t.Errorf("%s: a malformed request reached a port %d time(s)", rc.name, p.calls)
			}
		}
	}
}

// A malformed path id's own text never reaches the envelope: the parsers
// quote their input, and a path segment is whatever a caller typed.
func TestAMalformedPathIDIsNotEchoed(t *testing.T) {
	const typed = "someone-typed-this-7c21"
	h := handler(authenticated, errors.New("no use case should run"))
	for _, path := range []string{
		"/accounts/" + typed,
		"/accounts/" + typed + "/story",
	} {
		if rec := get(h, path); strings.Contains(rec.Body.String(), typed) {
			t.Errorf("GET %s echoed the id: %s", path, rec.Body.String())
		}
	}
}

// The read bodies lost `ok` and nothing else.
func TestReadBodiesCarryNoOk(t *testing.T) {
	p := &okPorts{}
	h := handlerOver(authenticated, p, p)
	for _, path := range []string{"/accounts/10000001", "/accounts/10000001/story"} {
		rec := get(h, path)
		if rec.Code != http.StatusOK {
			t.Fatalf("GET %s answered %d: %s", path, rec.Code, rec.Body.String())
		}
		if _, has := bodyOf(t, rec)["ok"]; has {
			t.Errorf("GET %s still carries `ok`: %s", path, rec.Body.String())
		}
	}
}

// The messaging addresses of this server are gone, not aliased: whoever holds the
// shared bearer reaches no chat with it.
func TestTheOldMessagingAddressesAreGone(t *testing.T) {
	h := handlerOver(authenticated, &okPorts{}, &okPorts{})
	thread := "/threads/" + room
	for _, path := range []string{
		"/events", thread + "/members", thread + "/messages", thread + "/messages/mid.$a",
		thread + "/messages/mid.$a/reaction", thread + "/typing", "/v1/self", "/v1/health", "/v1/reads",
		"/v1/actions", "/v1/actions/a", "/v1/attachments/k", "/send", "/react", "/unsend",
	} {
		for _, method := range []string{http.MethodGet, http.MethodPost, http.MethodPut, http.MethodDelete} {
			if rec := do(h, method, path, `{"text":"hi"}`); rec.Code != http.StatusNotFound {
				t.Errorf("%s %s answered %d, want 404", method, path, rec.Code)
			}
		}
	}
}

// /health keeps its operational body, `ok` included: it is not a resource,
// and the container healthcheck and Nora's identity read both depend on it.
func TestHealthIsUnchanged(t *testing.T) {
	rec := get(handler(authenticated, nil), "/health")
	if rec.Code != http.StatusOK {
		t.Fatalf("/health answered %d", rec.Code)
	}
	b := bodyOf(t, rec)
	for _, key := range []string{"ok", "session", "connected", "seq", "self"} {
		if _, has := b[key]; !has {
			t.Errorf("/health lost %q: %v", key, b)
		}
	}
}

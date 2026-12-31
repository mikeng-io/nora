package httptransport

// The bridge's part of Nora's API (docs/design/api/conventions.md), to the callers it knows; at the
// root whether it lives, whether it is ready and its metrics, to anybody on the private network.
// The Python bridges' is nora/platform/bridge/serving.py.

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/observability"

	"go.opentelemetry.io/otel/trace"
	"golang.org/x/sync/singleflight"
)

const (
	partName = "instagram-bridge"
	// The outcomes of the contract that are said here.
	outcomeOK          = "ok"
	outcomeNothing     = "nothing_found"
	outcomeUnavailable = "unavailable"
	outcomeComplete    = "complete"
	outcomePending     = "pending"
	outcomeDenied      = "denied"
	outcomeRejected    = "rejected"
	outcomeUnsupported = "unsupported"
	outcomeUncertain   = "uncertain"

	maxQueryBody     = 4096
	maxOperationBody = 1 << 20
)

// Part is what the bridge serves of Nora's API.
type Part struct {
	App     *app.Service
	Callers *Callers
	// Store is the ledger of operations; without it none is done.
	Store   Ledger
	Custody *bridge.Custody
	Metrics *bridge.Metrics
	// NotSetUp says that no credential was ever given, so the bridge waits; nil where one was.
	NotSetUp func() bool
	// NotCapturing is the one word for why what arrives cannot be kept, "" while it can.
	NotCapturing func() string
	// HandOver reports the intake hand-over part's closed health summary.
	HandOver func() bridge.HandOverReport
	// StartedAt is when the program began.
	StartedAt time.Time

	begun   begun
	threads singleflight.Group
}

// envelope is the six parts of every answer.
type envelope struct {
	Outcome string     `json:"outcome"`
	Payload any        `json:"payload"`
	When    instant    `json:"when"`
	From    sourceBody `json:"from"`
	Scope   *scopeBody `json:"scope"`
	Trace   *string    `json:"trace"`
}

type sourceBody struct {
	Source   string   `json:"source"`
	Complete bool     `json:"complete"`
	Failed   []string `json:"failed"`
}

type scopeBody struct {
	Kind string `json:"kind"`
}

// instant is a time as the contract writes one, with its offset.
type instant time.Time

func (i instant) MarshalJSON() ([]byte, error) {
	return []byte(time.Time(i).UTC().Format(`"2006-01-02T15:04:05.000000Z07:00"`)), nil
}

// page is a whole collection, or the part of it before next_cursor.
type page[T any] struct {
	Items      []T     `json:"items"`
	Order      string  `json:"order"`
	NextCursor *string `json:"next_cursor"`
	Complete   bool    `json:"complete"`
}

func pageOf[T any](items []T) *page[T] { return &page[T]{Items: items, Order: "id", Complete: true} }

// answer writes the envelope: 503 where nothing is known, `status` otherwise.
func answer(w http.ResponseWriter, r *http.Request, status int, outcome string, payload any) {
	body := envelope{
		Outcome: outcome, Payload: payload, When: instant(time.Now()),
		From:  sourceBody{Source: partName, Complete: true, Failed: []string{}},
		Scope: &scopeBody{Kind: "installation"},
	}
	if outcome == outcomeUnavailable || outcome == outcomeUncertain {
		status, body.Payload = http.StatusServiceUnavailable, nil
		body.From.Complete, body.From.Failed = false, []string{partName}
	}
	if span := trace.SpanContextFromContext(r.Context()); span.IsValid() {
		id := span.TraceID().String()
		body.Trace = &id
	}
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, status, body)
}

// refuse says why nothing was asked of anybody, in the words of the document.
func refuse(w http.ResponseWriter, status int, word string) {
	writeJSON(w, status, map[string]string{"error": word})
}

func badRequest(w http.ResponseWriter) { refuse(w, http.StatusBadRequest, "bad_request") }
func notFound(w http.ResponseWriter)   { refuse(w, http.StatusNotFound, "not_found") }

type callerHandler func(w http.ResponseWriter, r *http.Request, caller Caller)

// Handler serves the part. It takes the paths Serves names.
func (p *Part) Handler() http.Handler {
	known := http.NewServeMux()
	route := func(pattern string, allowed func(Caller) bool, h callerHandler) {
		known.HandleFunc(pattern, func(w http.ResponseWriter, r *http.Request) {
			caller, _ := p.Callers.identify(r)
			switch {
			case !allowed(caller):
				notFound(w)
			case r.URL.RawQuery != "":
				badRequest(w)
			default:
				h(w, r, caller)
			}
		})
	}
	anybody := func(Caller) bool { return true }
	service := func(c Caller) bool { return !c.Operator }
	reader := func(collection string) func(Caller) bool {
		return func(c Caller) bool { return c.reads(collection) }
	}
	health := func(c Caller) bool { return c.Operator || c.whole() }
	route("GET /v1/contract", anybody, p.document)
	route("GET /v1/system/health", health, p.healthList)
	route("GET /v1/system/health/{id}", health, p.healthItem)
	route("GET /v1/platform/own-accounts", reader("own-accounts"), p.ownAccounts)
	route("POST /v1/platform/queries", service, p.query)
	route("POST /v1/platform/operations", service, p.submit)
	route("GET /v1/platform/operations/{id}", service, p.operation)
	route("GET /v1/platform/blobs/{key}", reader("blobs"), p.file)
	route("PUT /v1/platform/blobs/{key}", reader("blobs"), p.takeFile)
	known.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) { notFound(w) })

	// Only a known caller's request is traced, and by its pattern: a raw path is the caller's words.
	traced := observability.TraceHTTP(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, pattern := known.Handler(r)
		observability.PatternOnlyRoute(pattern, known.ServeHTTP)(w, r)
	}))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if isRoot(r.URL.Path) {
			p.root(w, r)
			return
		}
		if _, ok := p.Callers.identify(r); !ok {
			refuse(w, http.StatusUnauthorized, "unauthorized")
			return
		}
		traced.ServeHTTP(w, r)
	})
}

func isRoot(path string) bool { return path == "/live" || path == "/ready" || path == "/metrics" }

// Serves says whether a path is the part's; every other is of the social addresses.
func (p *Part) Serves(path string) bool { return isRoot(path) || strings.HasPrefix(path, "/v1/") }

// NotReady is why nobody can ask yet, "" when Nora can.
func (p *Part) NotReady() string {
	if p.Callers.Knows(Nora.Name) {
		return ""
	}
	return RecogniserEnv + " is not set, so Nora cannot be told from anybody else"
}

func (p *Part) root(w http.ResponseWriter, r *http.Request) {
	switch {
	case r.Method != http.MethodGet && r.Method != http.MethodHead:
		notFound(w)
	case r.URL.Path == "/live":
		writeJSON(w, http.StatusOK, map[string]bool{"live": true})
	case r.URL.Path == "/metrics":
		w.Header().Set("Content-Type", "text/plain; version=0.0.4")
		_, _ = io.WriteString(w, p.Metrics.Render())
	default:
		if why := p.NotReady(); why != "" {
			writeJSON(w, http.StatusServiceUnavailable, map[string]any{"ready": false, "reason": why})
			return
		}
		writeJSON(w, http.StatusOK, map[string]bool{"ready": true})
	}
}

func (p *Part) document(w http.ResponseWriter, _ *http.Request, _ Caller) {
	w.Header().Set("Content-Type", "application/json")
	_, _ = w.Write(contractJSON)
}

// body reads a JSON object of at most limit bytes and answers itself when there is none.
func body(w http.ResponseWriter, r *http.Request, limit int64) (object, bool) {
	raw, status := readBody(w, r, limit, bodyReadTimeout)
	switch status {
	case http.StatusOK:
	case http.StatusRequestEntityTooLarge:
		refuse(w, status, "payload_too_large")
		return nil, false
	case http.StatusServiceUnavailable:
		refuse(w, status, outcomeUnavailable)
		return nil, false
	default:
		badRequest(w)
		return nil, false
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	var said object
	if !utf8.Valid(raw) || decoder.Decode(&said) != nil || said == nil || decoder.More() {
		badRequest(w)
		return nil, false
	}
	return said, true
}

// into puts what was checked into the struct it is done from. It never reads the body again: of a
// field that stands there twice, only the one that was checked is done.
func into(said object, op any) bool {
	raw, err := json.Marshal(said)
	return err == nil && json.Unmarshal(raw, op) == nil
}

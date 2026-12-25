// door.go is the bridge's part of Nora's API. This file is the social addresses, nouns (an account, a
// post), and `/health` beside them, which keep their own shape until `sources` serves what they say:
// success is the resource itself, and failure is one envelope by one table (errors.go).

// Package httptransport is the bridge's HTTP surface (docs/design/platform/instagram.md). A handler
// parses the path and the body, calls ONE use case and writes what it returned; it never imports
// instameow or a struct of the wire.
package httptransport

import (
	"net/http"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
	"instagram-bridge/internal/observability"
)

// Server is the social addresses, and the bridge's own /health beside them. They
// keep this shape until `sources` serves what they say; messaging is Part's.
type Server struct {
	app       *app.Service
	metrics   *bridge.Metrics
	startedAt time.Time
}

// New builds the surface. startedAt is the process start, for /health's
// uptime.
func New(svc *app.Service, metrics *bridge.Metrics, startedAt time.Time) *Server {
	return &Server{app: svc, metrics: metrics, startedAt: startedAt}
}

// Routes is the whole handler, traced.
func (s *Server) Routes() http.Handler {
	mux := http.NewServeMux()
	// The session as the social poller and the session probe ask for it.
	mux.HandleFunc("GET /health", s.handleHealth)
	// Each route is traced by its PATTERN; one whose path names somebody's content uses
	// PatternOnlyRoute. The first is account search and lookup by username (accounts_search.go).
	mux.HandleFunc("GET /accounts", observability.Route("GET /accounts", s.handleAccountsSearch))
	// ONE account resource. The social fields are not a second noun — they
	// are more of this one — so they are merged into this read rather than
	// given a path of their own. The response says which upstream halves
	// answered.
	mux.HandleFunc("GET /accounts/{igid}", observability.Route("GET /accounts/{igid}", s.handleProfile))
	// The only path to a story anywhere. The social stream's poller reads
	// members' stories (docs/design/cognition/loop.md), and
	// the read never marks one seen. A sub-resource of the account,
	// because that is what it is.
	mux.HandleFunc("GET /accounts/{igid}/story", observability.Route("GET /accounts/{igid}/story", s.handleStory))
	// One page of the account's posts and reels, newest first, paged by
	// `?after=`. PatternOnlyRoute: the page is somebody's content,
	// and the cursor is Instagram's opaque state, neither of which may become
	// a span attribute value.
	mux.HandleFunc("GET /accounts/{igid}/items", observability.PatternOnlyRoute("GET /accounts/{igid}/items", s.handleItems))
	// One post, every item in it (). Traced by PATTERN ONLY: the
	// shortcode names somebody's post and never becomes a span attribute
	// value.
	mux.HandleFunc("GET /posts/{shortcode}", observability.PatternOnlyRoute("GET /posts/{shortcode}", s.handlePost))
	// The comment-mentions probe (mentions.go). No path variable, but
	// PatternOnlyRoute anyway: a comment's text and a commenter's identity
	// must never enter a span, the same guarantee the other content-bearing
	// routes already get from it.
	mux.HandleFunc("GET /mentions", observability.PatternOnlyRoute("GET /mentions", s.handleMentions))
	// A post's comments, and the bridge's ONE public write: a reply under a
	// summons (comments.go; docs/design/platform/instagram.md). PatternOnlyRoute: the shortcode names
	// somebody's post, and the reply_to query and the body carry comment ids
	// and people's words, none of which may become a span attribute.
	mux.HandleFunc("GET /posts/{shortcode}/comments", observability.PatternOnlyRoute("GET /posts/{shortcode}/comments", s.handleComments))
	mux.HandleFunc("POST /posts/{shortcode}/comments", observability.PatternOnlyRoute("POST /posts/{shortcode}/comments", s.handlePostComment))
	return observability.TraceHTTP(mux)
}

// --- /health ------------------------------------------------------------------

type healthBody struct {
	OK            bool                `json:"ok"`
	Session       domain.SessionState `json:"session"`
	Connected     bool                `json:"connected"`
	Seq           int64               `json:"seq"`
	Detail        string              `json:"detail,omitempty"`
	Self          selfBody            `json:"self"`
	UptimeSeconds int                 `json:"uptime_seconds"`
}

// handleHealth ALWAYS answers 200 while the HTTP server serves.
//
// Instagram challenges are routine, so a checkpointed session is a normal
// operating state the bridge must DESCRIBE, not a condition to fail on. A
// non-200 would make the container healthcheck flap on an ordinary captcha
// and restart a process whose restart fixes nothing.
func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	snap := s.app.Health()
	writeJSON(w, http.StatusOK, healthBody{
		OK:            true,
		Session:       snap.State,
		Connected:     snap.Connected,
		Seq:           snap.Seq,
		Detail:        snap.Detail,
		Self:          selfBody(snap.Self),
		UptimeSeconds: int(time.Since(s.startedAt).Seconds()),
	})
}

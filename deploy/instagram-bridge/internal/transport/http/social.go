package httptransport

import (
	"errors"
	"log/slog"
	"net/http"
	"strings"

	"instagram-bridge/internal/domain"
	"instagram-bridge/internal/observability"
)

// socialBodyLimit bounds a social write's request body: three short fields.
const socialBodyLimit = 4 << 10

// WriteRoutes is the surface for Nora's social write bridge, and nothing else. RequireTokens
// serves it to the write bearer alone. It performs `like` and `unlike`.
func (s *Server) WriteRoutes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /social/actions", observability.PatternOnlyRoute("POST /social/actions", s.handleSocialAction))
	mux.HandleFunc("GET /social/state", observability.PatternOnlyRoute("GET /social/state", s.handleSocialState))
	return observability.TraceHTTP(mux)
}

// socialAction is the write's body. `account` is the caller's own name for the one session here.
type socialAction struct {
	Account           string `json:"account"`
	Operation         string `json:"operation"`
	CanonicalTargetID string `json:"canonical_target_id"`
}

func (s *Server) handleSocialAction(w http.ResponseWriter, r *http.Request) {
	var req socialAction
	if _, ok := readJSON(w, r, socialBodyLimit, &req); !ok {
		return
	}
	// Named again here, so that the log never holds a word of the caller's.
	var operation string
	switch req.Operation {
	case "media_like":
		operation = "media_like"
	case "media_unlike":
		operation = "media_unlike"
	default:
		writeErrorEnvelope(w, http.StatusNotImplemented, "unsupported", "this bridge likes and unlikes, nothing else")
		return
	}
	code, ok := socialPost(w, req.CanonicalTargetID)
	if !ok {
		return
	}
	if err := s.app.SetLiked(r.Context(), code, operation == "media_like"); err != nil {
		failSocial(w, r, operation, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]bool{"ok": true})
}

func (s *Server) handleSocialState(w http.ResponseWriter, r *http.Request) {
	target := r.URL.Query().Get("canonical_target_id")
	if strings.HasPrefix(target, "account:") {
		writeErrorEnvelope(w, http.StatusNotImplemented, "unsupported", "this bridge reads the state of a like, nothing else")
		return
	}
	code, ok := socialPost(w, target)
	if !ok {
		return
	}
	liked, err := s.app.Liked(r.Context(), code)
	if err != nil {
		failSocial(w, r, "state", err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]bool{"liked": liked})
}

// socialPost reads a `post:<shortcode>` target, answering 400 for anything else.
func socialPost(w http.ResponseWriter, target string) (domain.Shortcode, bool) {
	raw, isPost := strings.CutPrefix(target, "post:")
	code, err := domain.ParseShortcode(raw)
	if !isPost || err != nil {
		writeErrorEnvelope(w, http.StatusBadRequest, "invalid_target", "the target must be post:<shortcode>")
		return domain.Shortcode{}, false
	}
	return code, true
}

// socialFailure names a failure in the write bridge's own words, not in this bridge's table: a
// 4xx says the act did not happen, `unavailable` that nothing was sent, and 409, 429 and
// `writes_blocked` halt every social write there.
func socialFailure(err error) (int, string) {
	var blocked *domain.ActionBlocked
	switch {
	case errors.Is(err, domain.ErrNeedsHuman):
		return http.StatusConflict, "needs_human"
	case errors.As(err, &blocked) && blocked.Reason == domain.BlockRateLimited:
		return http.StatusTooManyRequests, "http_429"
	case blocked != nil, errors.Is(err, domain.ErrWritesBlocked):
		return http.StatusForbidden, "writes_blocked"
	case errors.Is(err, domain.ErrInvalidID):
		return http.StatusBadRequest, "invalid_target"
	case errors.Is(err, domain.ErrNotFound):
		return http.StatusNotFound, "not_found"
	case errors.Is(err, domain.ErrUnsupported):
		return http.StatusNotImplemented, "unsupported"
	case errors.Is(err, domain.ErrUnavailable):
		return http.StatusServiceUnavailable, "unavailable"
	case errors.Is(err, domain.ErrNotPosted):
		return http.StatusUnprocessableEntity, "refused"
	default:
		return http.StatusBadGateway, "uncertain"
	}
}

func failSocial(w http.ResponseWriter, r *http.Request, operation string, err error) {
	status, code := socialFailure(err)
	slog.WarnContext(r.Context(), "social route failed", "operation", operation, "status", status, "code", code)
	writeErrorEnvelope(w, status, code, err.Error())
}

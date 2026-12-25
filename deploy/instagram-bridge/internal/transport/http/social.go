package httptransport

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"strings"

	"instagram-bridge/internal/domain"
	"instagram-bridge/internal/observability"
)

// socialBodyLimit bounds a social write's request body: three short fields, and a comment of 320
// characters even when each arrives as twelve bytes of JSON escapes.
const socialBodyLimit = 4 << 10

// WriteRoutes is the surface for Nora's social write bridge, and nothing else. RequireTokens
// serves it to the write bearer alone. It likes, unlikes, follows and comments.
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
	Text              string `json:"text"` // a comment's words
}

func (s *Server) handleSocialAction(w http.ResponseWriter, r *http.Request) {
	var req socialAction
	if ok := readJSON(w, r, socialBodyLimit, &req); !ok {
		return
	}
	// Named again here, so that the log never holds a word of the caller's.
	var operation string
	switch req.Operation {
	case "media_like":
		operation = "media_like"
	case "media_unlike":
		operation = "media_unlike"
	case "media_comment":
		operation = "media_comment"
	case "user_follow":
		operation = "user_follow"
	default:
		writeErrorEnvelope(w, http.StatusNotImplemented, "unsupported",
			"this bridge likes, unlikes, follows and comments, nothing else")
		return
	}
	if err := s.perform(r.Context(), operation, req); err != nil {
		failSocial(w, r, operation, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]bool{"ok": true})
}

// perform parses what the operation takes and does it.
func (s *Server) perform(ctx context.Context, operation string, req socialAction) error {
	switch operation {
	case "user_follow":
		account, err := domain.ParseFollowTarget(req.CanonicalTargetID)
		if err != nil {
			return err
		}
		return s.app.Follow(ctx, account)
	case "media_comment":
		media, err := domain.ParseCommentTarget(req.CanonicalTargetID)
		if err != nil {
			return err
		}
		text, err := domain.ParseOwnComment(req.Text)
		if err != nil {
			return err
		}
		return s.app.CommentOn(ctx, media, text)
	}
	target, err := domain.ParseLikeTarget(req.CanonicalTargetID)
	if err != nil {
		return err
	}
	return s.app.SetLiked(ctx, target, operation == "media_like")
}

// state is what holds of a target now: a like, or a follow and a request to follow.
func (s *Server) state(ctx context.Context, raw string) (map[string]bool, error) {
	if strings.HasPrefix(raw, "account:") {
		account, err := domain.ParseFollowTarget(raw)
		if err != nil {
			return nil, err
		}
		following, requested, err := s.app.Following(ctx, account)
		return map[string]bool{"following": following, "requested": requested}, err
	}
	target, err := domain.ParseLikeTarget(raw)
	if err != nil {
		return nil, err
	}
	liked, err := s.app.Liked(ctx, target)
	return map[string]bool{"liked": liked}, err
}

func (s *Server) handleSocialState(w http.ResponseWriter, r *http.Request) {
	state, err := s.state(r.Context(), r.URL.Query().Get("canonical_target_id"))
	if err != nil {
		failSocial(w, r, "state", err)
		return
	}
	writeJSON(w, http.StatusOK, state)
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
	case errors.Is(err, domain.ErrInvalidOwnComment):
		return http.StatusBadRequest, "invalid_text"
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

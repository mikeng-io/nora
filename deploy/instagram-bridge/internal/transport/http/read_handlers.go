package httptransport

import (
	"net/http"
	"strings"
	"unicode"

	"instagram-bridge/internal/domain"
)

// Every path id is parsed HERE, at the edge, before the use case runs, so a
// malformed one is 400 whatever the session's state (docs/design/platform/instagram.md «Messaging contract»: "a
// malformed id is 400 before any use case runs"). Before bridge.md the parse sat
// behind the session gate and a checkpointed session answered 409 first; that
// was the reorder debt accounts_search.go's header named.
//
// The refusal messages are FIXED: the parsers' own error text quotes the raw
// input, and a path segment is whatever a caller typed.

const invalidIGIDMessage = "igid must be a positive decimal instagram account id"

func igidFromPath(w http.ResponseWriter, r *http.Request) (domain.IGID, bool) {
	igid, err := domain.ParseIGID(r.PathValue("igid"))
	if err != nil {
		invalidRequest(w, invalidIGIDMessage)
		return domain.IGID{}, false
	}
	return igid, true
}

// handleProfile answers GET /accounts/{igid}: the account, and the outcome of
// its independent social half.
//
// The IGID, not the fbid: this is the social id space. A messaging fbid is
// also a decimal string, so it validates, and then names a different account
// or none at all.
func (s *Server) handleProfile(w http.ResponseWriter, r *http.Request) {
	igid, ok := igidFromPath(w, r)
	if !ok {
		return
	}
	read, err := s.app.ReadAccount(r.Context(), igid)
	if err != nil {
		failEnvelope(r.Context(), w, "profile", err, "igid", igid.String())
		return
	}
	writeJSON(w, http.StatusOK, profileOf(read.Account, read.Social))
}

// handleStory answers GET /accounts/{igid}/story.
func (s *Server) handleStory(w http.ResponseWriter, r *http.Request) {
	igid, ok := igidFromPath(w, r)
	if !ok {
		return
	}
	story, err := s.app.ReadStory(r.Context(), igid)
	if err != nil {
		failEnvelope(r.Context(), w, "story", err, "igid", igid.String())
		return
	}
	for _, it := range story.Items {
		s.countTags("tags_story_frame", it.Tagged)
		s.countTags("mentions_story_frame", it.Mentioned)
	}
	writeJSON(w, http.StatusOK, storyOf(story))
}

// countTags counts one item's tag or mention state at /metrics, never a
// handle. A re-read of the same item counts again.
func (s *Server) countTags(of string, t domain.Tags) {
	s.metrics.Count("item_" + of + "_" + string(t.State))
}

// maxCursorLength bounds `?after=`. The cursor is Instagram's opaque
// `end_cursor`, handed back unchanged; nothing longer than this has a reason
// to be one, and an unbounded query value would ride into the request body.
const maxCursorLength = 1024

// handleItems answers GET /accounts/{igid}/items?after=<cursor>&username=<u>:
// one page of the account's posts and reels, newest first. `next_cursor` is
// null at the end of the timeline. `username` is optional: given, the bridge
// skips the profile read and pages that username, refusing the page unless
// every item's owner is the igid; it must be a bare handle (no `@`).
func (s *Server) handleItems(w http.ResponseWriter, r *http.Request) {
	igid, ok := igidFromPath(w, r)
	if !ok {
		return
	}
	after := r.URL.Query().Get("after")
	if len(after) > maxCursorLength || strings.ContainsFunc(after, unicode.IsControl) {
		invalidRequest(w, "after must be the next_cursor a previous page returned")
		return
	}
	var username domain.Username
	if raw := r.URL.Query().Get("username"); raw != "" {
		u, err := domain.ParseUsername(raw)
		// Strict: the bare handle only. ParseUsername also accepts a leading
		// `@`, which a caller holding the profile's own value never sends.
		if err != nil || u.String() != raw {
			invalidRequest(w, "username must be an instagram username, without @")
			return
		}
		username = u
	}
	page, err := s.app.ReadItems(r.Context(), igid, username, after)
	if err != nil {
		failEnvelope(r.Context(), w, "items", err, "igid", igid.String())
		return
	}
	for _, it := range page.Items {
		s.countTags("tags_"+it.Kind, it.Tagged)
	}
	writeJSON(w, http.StatusOK, itemsOf(page))
}

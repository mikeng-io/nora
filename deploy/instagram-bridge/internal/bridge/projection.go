package bridge

// The validated admission projection: `{dir}/instagram.json`, written by the
// app and mounted read-only. The bridge polls mtime and keeps the last good
// document on a parse failure — a half-written file degrades nothing —
// while a bridge that has NEVER seen a valid projection refuses durable
// capture (the upstream gate).
//
// Rule (frozen contract): a denied room means NO body and NO attachment
// capture at all; an admitted event is stamped with the applied revision.

import (
	"context"
	"encoding/json"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Projection is the file's shape, exactly as the wire contract freezes it.
// revision stays an exact JSON integer — Go decodes straight into the int64
// field, never through float64, so values up to 2^53-1 round-trip.
type Projection struct {
	Revision              int                 `json:"revision"`
	GeneratedMS           int64               `json:"generated_ms"`
	Enabled               bool                `json:"enabled"`
	AccountKey            string              `json:"account_key"`
	Rooms                 []string            `json:"rooms"`
	DMAllowedSenders      []string            `json:"dm_allowed_senders"`
	SelfAliases           []string            `json:"self_aliases"`
	DeterministicTriggers []string            `json:"deterministic_triggers"`
	ReceiptEmoji          *string             `json:"receipt_emoji"`
	RoomReceiptSenders    map[string][]string `json:"room_receipt_senders"`
	// Withheld is set only when the publisher could not vouch for any list.
	Withheld string `json:"access_unknown"`
}

// FirstAccount says until when anybody may send the private message that claims a first account,
// and which claimed accounts may send the one that undoes it. It stands beside the list, and only
// while somebody waits or has claimed one.
type FirstAccount struct {
	LinkUntilMS   int64    `json:"link_until_ms"`
	UnlinkSenders []string `json:"unlink_senders"`
}

// AdmitsCommand is `admits_command` of nora/platform/bridge/service.py: whether this is one of
// the two private messages of a first account, whole, from somebody who may send it now. Who may
// is read for such a message alone.
func (s *ProjectionSource) AdmitsCommand(env *Envelope, nowMS int64) bool {
	if s == nil {
		return false
	}
	if p := s.Current(); p == nil || !p.Enabled || env.Kind != KindMessage ||
		env.ConversationType != "dm" || env.Message == nil || len(env.Attachments) > 0 ||
		holds(env.Message["media"]) || holds(env.Message["quote"]) || holds(env.Message["edit_of"]) {
		return false
	}
	body, _ := env.Message["body"].(string)
	said := strings.ToLower(strings.TrimSpace(body))
	if said != "!!!link" && said != "!!!unlink" {
		return false
	}
	var opened FirstAccount
	raw, err := os.ReadFile(strings.TrimSuffix(s.path, ".json") + ".first-account.json")
	if err != nil || json.Unmarshal(raw, &opened) != nil {
		return false
	}
	if said == "!!!unlink" {
		return member(opened.UnlinkSenders, env.SenderID)
	}
	return nowMS < opened.LinkUntilMS
}

// holds reports whether a message's field carries anything, however empty is written there.
func holds(field any) bool {
	switch f := field.(type) {
	case nil:
		return false
	case map[string]any:
		return f != nil
	case []map[string]any:
		return len(f) > 0
	case []any:
		return len(f) > 0
	}
	return true
}

// unknownReasons are those of nora/platform/bridge/admission.py, `UnknownReason`.
var unknownReasons = []string{"settings_unloaded", "grants_unreadable", "account_mismatch", "list_unreadable"}

// AccessUnknown says why nobody can tell which rooms are allowed, or "" when
// this list decides. It is not a denied room: what is dropped is counted.
func (p *Projection) AccessUnknown() string {
	switch {
	case p != nil && p.Withheld == "":
		return ""
	case p != nil && member(unknownReasons, p.Withheld):
		return p.Withheld
	default:
		return "list_unreadable"
	}
}

// member reports whether id is in the list — the literal "*" is the
// contract's policy wildcard, only meaningful inside room_receipt_senders.
func member(list []string, id string) bool {
	for _, s := range list {
		if s == id {
			return true
		}
	}
	return false
}

// Admit reports whether this projection lets the conversation in — the
// CAPTURE decision — and, separately, the sender-level receipt grant of an
// admitted event. Capture admission never implies a receipt grant: the two
// returns are independent answers, not one answer reused.
//
// `conversationType` carries the wire's conversation_type; Instagram's
// inbound delta has no group/DM discriminator, so callers pass what the
// event says (usually "group"). dm_allowed_senders binds only on an actual
// "dm" — and never grants a group receipt.
func (p *Projection) Admit(conversationID, conversationType, senderID string) (admitted, receiptGranted bool) {
	if p == nil || !p.Enabled {
		return false, false
	}
	allowed := member(p.Rooms, conversationID)
	if !allowed && conversationType == "dm" {
		allowed = member(p.DMAllowedSenders, senderID)
	}
	if !allowed {
		return false, false
	}
	return true, p.ReceiptGranted(conversationID, conversationType, senderID)
}

// ReceiptGranted is the sender-authorization half of receipt eligibility —
// checked at capture AND re-checked against the CURRENT projection before a
// queued receipt fires, so a later revocation suppresses the pending phase
// before any external effect.
//
// Group receipts require room_receipt_senders[conversationID] membership or
// the literal "*" policy wildcard; a missing field or missing room entry is
// a deny, never an inferred grant. DM receipts require dm_allowed_senders
// membership — the two grants are never interchangeable.
func (p *Projection) ReceiptGranted(conversationID, conversationType, senderID string) bool {
	if p == nil || !p.Enabled {
		return false
	}
	if conversationType == "dm" {
		return member(p.DMAllowedSenders, senderID)
	}
	senders, ok := p.RoomReceiptSenders[conversationID]
	if !ok {
		return false
	}
	for _, s := range senders {
		if s == "*" || s == senderID {
			return true
		}
	}
	return false
}

// ProjectionSource polls the file and serves the last good document.
type ProjectionSource struct {
	path string

	mu      sync.RWMutex
	current *Projection
	mtime   time.Time
	// seenValid is "a valid projection has been loaded at least once" — the
	// gate that refuses capture until the app has published one.
	seenValid atomic.Bool
}

func NewProjectionSource(dir, platform string) *ProjectionSource {
	return &ProjectionSource{path: filepath.Join(dir, platform+".json")}
}

// Poll reloads the file when its mtime changed; on a parse or read failure
// the last good document is kept and the failure is logged (no silent
// projection swap, no dropped admission on a torn write).
func (s *ProjectionSource) Poll(ctx context.Context) {
	st, err := os.Stat(s.path)
	if err != nil {
		if !os.IsNotExist(err) {
			slog.WarnContext(ctx, "projection stat failed", "error", err)
		}
		return
	}
	s.mu.RLock()
	fresh := st.ModTime().Equal(s.mtime)
	s.mu.RUnlock()
	if fresh {
		return
	}
	raw, err := os.ReadFile(s.path)
	if err != nil {
		slog.WarnContext(ctx, "projection read failed; keeping last good", "error", err)
		return
	}
	var p Projection
	if err := json.Unmarshal(raw, &p); err != nil {
		slog.ErrorContext(ctx, "projection invalid; keeping last good", "error", err)
		return
	}
	s.mu.Lock()
	s.current = &p
	s.mtime = st.ModTime()
	s.mu.Unlock()
	if p.AccessUnknown() == "" {
		s.seenValid.Store(true)
	}
	slog.InfoContext(ctx, "admission projection loaded", "revision", p.Revision, "rooms", len(p.Rooms), "enabled", p.Enabled)
}

// Current is the last good document, or nil until one has been validated.
func (s *ProjectionSource) Current() *Projection {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.current
}

// SeenValid is the startup gate: false until one valid projection exists.
func (s *ProjectionSource) SeenValid() bool { return s.seenValid.Load() }

package httptransport

// What the bridge tells: Nora's own account, a chat, who is in it, and how the bridge is.

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"slices"
	"strings"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
)

type ownAccountItem struct {
	ID       string   `json:"id"`
	Name     *string  `json:"name"`
	Accounts []string `json:"accounts"`
}

type roomItem struct {
	ID       string   `json:"id"`
	Name     *string  `json:"name"`
	Server   *string  `json:"server"` // Instagram has none
	Category *string  `json:"category"`
	Threads  []string `json:"threads"`
}

type memberItem struct {
	ID       string   `json:"id"`
	Name     *string  `json:"name"`
	Names    []string `json:"names"`
	Accounts []string `json:"accounts"`
	Bot      *bool    `json:"bot"` // Instagram does not say
}

type healthPart struct {
	ID                    string   `json:"id"`
	State                 string   `json:"state"`
	Reason                *string  `json:"reason"`
	LastEventAgeSeconds   *float64 `json:"last_event_age_seconds"`
	SetAside              *int     `json:"set_aside"`
	SetAsideOldestSeconds *float64 `json:"set_aside_oldest_seconds"`
}

// told is s, or null where Instagram said nothing.
func told(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

func (p *Part) read(w http.ResponseWriter, r *http.Request, contract, collection, outcome string, payload any) {
	p.Metrics.APIRead(contract, collection, outcome)
	answer(w, r, http.StatusOK, outcome, payload)
}

// ownAccounts tells who is signed in now. The identity kept from an earlier sign-in is not told:
// the next one may be another account's (docs/design/platform/liveness.md).
func (p *Part) ownAccounts(w http.ResponseWriter, r *http.Request, _ Caller) {
	now := p.App.Health()
	self := now.Self
	if now.State != domain.StateAuthenticated || self.FBID == "" {
		p.read(w, r, "platform", "own-accounts", outcomeUnavailable, nil)
		return
	}
	account := ownAccountItem{ID: self.FBID, Name: told(self.Username), Accounts: []string{self.FBID}}
	if self.IGID != "" && self.IGID != self.FBID {
		account.Accounts = append(account.Accounts, self.IGID)
	}
	p.read(w, r, "platform", "own-accounts", outcomeOK, pageOf([]ownAccountItem{account}))
}

// asked is the body of any query.
type asked struct {
	Collection string
	Room       *string
	Within     *string
	Limit      *int
	Cursor     *string
}

const defaultPageLimit = 25

func (p *Part) query(w http.ResponseWriter, r *http.Request, caller Caller) {
	said, ok := body(w, r, maxQueryBody)
	if !ok {
		return
	}
	collection, _ := said["collection"].(string)
	if !slices.Contains([]string{"rooms", "members", "activity"}, collection) {
		badRequest(w)
		return
	}
	if !caller.reads(collection) {
		notFound(w)
		return
	}
	var q asked
	if !contract.accepts("platform_"+collection+".query", said) || !into(said, &q) {
		badRequest(w)
		return
	}
	if collection == "activity" { // what somebody is doing now is never told
		p.read(w, r, "platform", collection, outcomeUnavailable, nil)
		return
	}
	if (q.Room == nil) == (q.Within == nil) {
		badRequest(w)
		return
	}
	after, ok := afterCursor(q.Cursor)
	if !ok {
		badRequest(w)
		return
	}
	if q.Within != nil { // a chat is on no server
		p.read(w, r, "platform", collection, outcomeNothing, nil)
		return
	}
	room, err := domain.ParseThreadFBID(*q.Room)
	if err != nil {
		p.read(w, r, "platform", collection, outcomeNothing, nil)
		return
	}
	thread, err := p.thread(r.Context(), room)
	if err != nil {
		slog.WarnContext(r.Context(), "chat not read", "reason", failureOf(err))
		p.read(w, r, "platform", collection, outcomeUnavailable, nil)
		return
	}
	if collection == "rooms" {
		p.read(w, r, "platform", collection, outcomeOK, pageOf([]roomItem{
			{ID: *q.Room, Name: told(thread.Title), Threads: []string{}}}))
		return
	}
	limit := defaultPageLimit
	if q.Limit != nil {
		limit = *q.Limit
	}
	p.read(w, r, "platform", collection, outcomeOK, membersPage(thread.Members, after, limit))
}

// thread reads one chat whole. Who is in a chat and what it is called are asked at the same moment,
// and one question of Instagram answers both.
func (p *Part) thread(ctx context.Context, room domain.ThreadFBID) (domain.Thread, error) {
	read, err, _ := p.threads.Do(room.String(), func() (any, error) {
		ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 20*time.Second)
		defer cancel()
		return p.App.Members(ctx, room)
	})
	if err != nil {
		return domain.Thread{}, err
	}
	return read.(domain.Thread), nil
}

// membersPage is who comes after `after`, by the messaging id: the only one a message names
// somebody by.
func membersPage(members []domain.Member, after string, limit int) *page[memberItem] {
	items := make([]memberItem, 0, len(members))
	for _, m := range members {
		if m.FBID <= after {
			continue
		}
		names := slices.DeleteFunc([]string{m.FullName, m.Username}, func(n string) bool { return n == "" })
		item := memberItem{ID: m.FBID, Names: names, Accounts: []string{m.FBID}}
		if len(names) > 0 {
			item.Name = &names[0]
		}
		items = append(items, item)
	}
	slices.SortFunc(items, func(a, b memberItem) int { return strings.Compare(a.ID, b.ID) })
	if len(items) <= limit {
		return pageOf(items)
	}
	next := pageOf(items[:limit])
	place, _ := json.Marshal(map[string]string{"after": items[limit-1].ID})
	cursor := base64.RawURLEncoding.EncodeToString(place)
	next.NextCursor = &cursor
	return next
}

func afterCursor(cursor *string) (string, bool) {
	if cursor == nil {
		return "", true
	}
	raw, err := base64.RawURLEncoding.Strict().DecodeString(*cursor)
	if err != nil {
		return "", false
	}
	var place struct{ After string }
	if json.Unmarshal(raw, &place) != nil || place.After == "" {
		return "", false
	}
	return place.After, true
}

// firstList is how long the publisher may take to write the first list of allowed rooms. It starts
// after the bridges, and only a new installation has none from before.
const firstList = 2 * time.Minute

// healthParts is the bridge's own health, by the names every bridge uses
// (docs/design/platform/liveness.md). A broken journal is told whatever else is wrong. Without a
// list of who is admitted it keeps the socket closed itself: told, but not beside a lost sign-in.
func (p *Part) healthParts() []healthPart {
	now := p.App.Health()
	var session, signIn string
	switch {
	case p.NotSetUp != nil && p.NotSetUp() && now.State != domain.StateAuthenticated:
		session, signIn = "not_set_up", "not_set_up"
	case now.State == domain.StateCheckpointed:
		session, signIn = "checkpointed", "checkpointed"
	case now.State != domain.StateAuthenticated && now.Detail != app.DetailStarting:
		session, signIn = "signed_out", "signed_out"
	case now.State != domain.StateAuthenticated, !now.HasClient, !now.Connected:
		session = "reconnecting"
	}
	capture := p.NotCapturing()
	if capture == bridge.NoAdmissionList && (signIn != "" || time.Since(p.StartedAt) < firstList) {
		capture = ""
	}
	part := func(id, reason string) healthPart {
		if reason == "" {
			return healthPart{ID: id, State: "ok"}
		}
		return healthPart{ID: id, State: outcomeUnavailable, Reason: &reason}
	}
	handOver := healthPart{ID: "hand-over", State: "ok"}
	if p.HandOver != nil {
		ho := p.HandOver()
		handOver.SetAside = ho.SetAside
		handOver.SetAsideOldestSeconds = ho.SetAsideOldestSeconds
		if ho.IntakeRefused != "" {
			reason := ho.IntakeRefused
			handOver.State = "degraded"
			handOver.Reason = &reason
		}
	}
	return []healthPart{
		part("capture", capture), handOver, part("session", session), part("sign-in", signIn),
	}
}

func (p *Part) healthList(w http.ResponseWriter, r *http.Request, _ Caller) {
	p.read(w, r, "system", "health", outcomeOK, pageOf(p.healthParts()))
}

func (p *Part) healthItem(w http.ResponseWriter, r *http.Request, _ Caller) {
	for _, part := range p.healthParts() {
		if part.ID == r.PathValue("id") {
			p.read(w, r, "system", "health", outcomeOK, part)
			return
		}
	}
	p.read(w, r, "system", "health", outcomeNothing, nil)
}

// failureOf is one word for what broke, never the error's own text: that can hold a name.
func failureOf(err error) string {
	switch {
	case errors.Is(err, domain.ErrNeedsHuman):
		return "checkpoint"
	case errors.Is(err, context.DeadlineExceeded), errors.Is(err, context.Canceled):
		return "timeout"
	case errors.Is(err, domain.ErrUnavailable):
		return "unavailable"
	case errors.Is(err, domain.ErrTooLarge):
		return "too_large"
	case errors.Is(err, domain.ErrUnsupported):
		return "unsupported"
	case errors.Is(err, domain.ErrInvalidID):
		return "invalid"
	case errors.Is(err, domain.ErrUpstreamRejected), errors.Is(err, domain.ErrNotFound):
		return "upstream"
	default:
		return "unknown"
	}
}

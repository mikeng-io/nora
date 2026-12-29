package httptransport

// What Nora asks of Instagram, written down in `bridge_action` before it is done
// (docs/design/api/conventions.md «Operations»). A row keeps the words nora/platform/bridge/operations.py
// gives it, so an act recorded before and sent again is still the same act.

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"strings"
	"sync"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
	"instagram-bridge/internal/observability"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"
)

// Ledger is the bridge's rows of `bridge_action`.
type Ledger interface {
	Begin(ctx context.Context, a bridge.Act) (bridge.BeginOutcome, *bridge.ActionRow, error)
	Get(ctx context.Context, actionID string) (*bridge.ActionRow, error)
	Finish(ctx context.Context, actionID, state, platformRef string, platformRefs []string, platformMS *int64, errKind, errMsg string) error
	// InAnotherRoom says that Nora has the message, and not in this room.
	InAnotherRoom(ctx context.Context, messageID, room string) (bool, error)
}

const (
	// performBudget bounds one act at Instagram, and recordBudget what is written of its end after it.
	performBudget = 45 * time.Second
	recordBudget  = 10 * time.Second
)

// operation is one of any kind; the document says which fields a kind has.
type operation struct {
	ID        string
	Kind      string
	Authority authority
	Direct    bool
	Thread    *string
	Subject   *string
	// Of a message somebody wrote: the room it is in, who wrote it and when.
	Room    string
	Account string
	SentAt  *time.Time `json:"sent_at"`

	Emoji  string
	Remove bool

	Text        string
	Mentions    []textMention
	Styles      []textFormat
	Preview     *pagePreview
	Attachments []attachedFile
	Quote       *quotedMessage
}

type authority struct {
	Kind       string `json:"kind"`
	ID         string `json:"id"`
	Generation *int   `json:"generation"`
}

type textMention struct {
	Start, Length int
	Account       string
	Handle        *string
}

type textFormat struct {
	Start, Length int
	Style         string
}

type pagePreview struct {
	URL, Title, Description string
	ImageDataURI            *string `json:"image_data_uri"`
}

type attachedFile struct {
	Key, Name string
	MediaType string `json:"media_type"`
	Animated  bool
}

type quotedMessage struct {
	ID      *string
	Account string
	SentAt  time.Time `json:"sent_at"`
}

// room is where it happens: the subject of a kind that is about the room itself.
func (o *operation) room() string {
	if o.Kind == "react" {
		return o.Room
	}
	return orEmpty(o.Subject)
}

func orEmpty(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// act is the operation in the words of its row.
func (o *operation) act(actionID string) bridge.Act {
	target := object{"kind": "group", "id": o.room(), "thread": orEmpty(o.Thread)}
	if o.Direct {
		target["kind"] = "dm"
	}
	a := bridge.Act{
		ID: actionID, OwnerKind: o.Authority.Kind, OwnerID: o.Authority.ID,
		OwnerGeneration: o.Authority.Generation, Op: o.Kind, TargetID: o.room(),
		Request: object{"target": target},
	}
	switch o.Kind {
	case "send":
		mentions, styles, attachments := []object{}, []object{}, []object{}
		for _, m := range o.Mentions {
			mentions = append(mentions, object{
				"start": m.Start, "length": m.Length, "recipient": m.Account, "handle": m.Handle})
		}
		for _, s := range o.Styles {
			styles = append(styles, object{
				"start": s.Start, "length": s.Length, "style": strings.ToUpper(s.Style)})
		}
		for _, f := range o.Attachments {
			attached := object{"key": f.Key, "file_name": f.Name, "media_type": f.MediaType}
			if f.Animated {
				attached["animated"] = true
			}
			attachments = append(attachments, attached)
		}
		a.Request["text"], a.Request["mentions"], a.Request["styles"] = o.Text, mentions, styles
		a.Request["attachments"], a.Request["preview"], a.Request["quote"] = attachments, nil, nil
		if p := o.Preview; p != nil {
			a.Request["preview"] = object{"url": p.URL, "title": p.Title,
				"description": p.Description, "image_data_uri": p.ImageDataURI}
		}
		if q := o.Quote; q != nil {
			a.Request["quote"] = object{"ts": q.SentAt.UnixMilli(), "author_id": q.Account,
				"platform_message_id": q.ID}
		}
	case "react":
		at := int64(0)
		if o.SentAt != nil {
			at = o.SentAt.UnixMilli()
		}
		a.Request["emoji"], a.Request["remove"] = o.Emoji, o.Remove
		a.Request["to_author"], a.Request["to_timestamp"] = o.Account, at
		a.Request["to_message_id"] = orEmpty(o.Subject)
	case "show_typing":
		a.Op = "typing"
	}
	return a
}

// operationItem is what became of an operation.
type operationItem struct {
	ID                string     `json:"id"`
	Kind              string     `json:"kind"`
	Subject           *string    `json:"subject"`
	Outcome           string     `json:"outcome"`
	Reason            *string    `json:"reason"`
	RecordedAt        instant    `json:"recorded_at"`
	Authority         *authority `json:"authority"`
	Messages          []string   `json:"messages"`
	SentAt            *instant   `json:"sent_at"`
	RetryAfterSeconds *float64   `json:"retry_after_seconds"`
	Linking           *struct{}  `json:"linking"`
}

func (p *Part) submit(w http.ResponseWriter, r *http.Request, caller Caller) {
	if len(r.Header.Values("Nora-Person")) > 0 { // a service acts for nobody who is signed in
		refuse(w, http.StatusForbidden, "different_person")
		return
	}
	said, ok := body(w, r, maxOperationBody)
	if !ok {
		return
	}
	kind, _ := said["kind"].(string)
	var op operation
	if !contract.accepts("platform_operations."+kind, said) || !into(said, &op) {
		badRequest(w)
		return
	}
	if !caller.whole() {
		notFound(w)
		return
	}
	outcome, item := outcomeUnsupported, (*operationItem)(nil)
	if contract.offers(kind) {
		outcome, item = p.record(r.Context(), caller, &op)
	}
	p.Metrics.APIOperation("platform", kind, outcome)
	var payload any
	if item != nil {
		payload = item
	}
	answer(w, r, http.StatusOK, outcome, payload)
}

// record does an operation once and says what became of it.
func (p *Part) record(ctx context.Context, caller Caller, op *operation) (string, *operationItem) {
	if p.Store == nil {
		return outcomeUnavailable, nil
	}
	actionID := caller.actionID(op.ID)
	mine, ok := p.begun.enter(ctx, actionID)
	if !ok {
		return outcomeUncertain, nil // whoever sent it left while the first was being written down
	}
	defer mine.leave()
	// From here on it goes on to its end, whether or not anybody still waits for the answer.
	ctx = context.WithoutCancel(ctx)
	act := op.act(actionID)
	act.NotYet = p.starting()
	beginning, cancel := context.WithTimeout(ctx, recordBudget)
	outcome, row, err := p.Store.Begin(beginning, act)
	cancel()
	if err != nil {
		slog.ErrorContext(ctx, "action store unavailable", "step", "begin")
		return outcomeUnavailable, nil
	}
	switch outcome {
	case bridge.BeginNotYet:
		return outcomeUnavailable, nil
	case bridge.BeginDenied:
		return refused(op, outcomeDenied, "not_authorised")
	case bridge.BeginConflict:
		p.Metrics.Count("action_conflicted")
		return refused(op, outcomeRejected, "operation_conflict")
	case bridge.BeginReplay:
		p.Metrics.Count("action_replayed")
		item := itemOf(op.ID, row, !mine.first)
		return item.Outcome, item
	}
	mine.written()
	return p.carryOut(ctx, actionID, op)
}

// starting is the time without a session that ends by itself, unlike one that waits for a person.
func (p *Part) starting() bool {
	now := p.App.Health()
	if now.State != domain.StateAuthenticated {
		return now.Detail == app.DetailStarting
	}
	return !now.HasClient
}

func (p *Part) carryOut(ctx context.Context, actionID string, op *operation) (string, *operationItem) {
	ctx, span := observability.Tracer().Start(ctx, "queue.deliver",
		trace.WithSpanKind(trace.SpanKindProducer), trace.WithAttributes(
			attribute.String("nora.trace_kind", "queue"), attribute.String("bridge.op", op.Kind)))
	defer span.End()
	performing, cancel := context.WithTimeout(ctx, performBudget)
	end := p.perform(performing, op)
	cancel()
	if end.state != bridge.ActionConfirmed {
		observability.Failed(span, end.reason)
	}
	recording, cancel := context.WithTimeout(ctx, recordBudget)
	defer cancel()
	first := ""
	if len(end.messages) > 0 {
		first = end.messages[0]
	}
	if err := p.Store.Finish(recording, actionID, end.state, first, end.messages, end.sentMS,
		end.reason, end.detail); err != nil {
		slog.ErrorContext(ctx, "action store unavailable", "step", "finish")
		return outcomeUncertain, nil
	}
	p.Metrics.Count("action_executed")
	if end.reason == outcomeUnsupported {
		p.Metrics.Count("action_unsupported")
	} else {
		p.Metrics.Count("action_" + end.state)
	}
	row, err := p.Store.Get(recording, actionID)
	if err != nil || row == nil {
		slog.ErrorContext(ctx, "action store unavailable", "step", "read back")
		return outcomeUncertain, nil
	}
	item := itemOf(op.ID, row, false)
	return item.Outcome, item
}

// refused is one that changed nothing, and is not recorded.
func refused(op *operation, outcome, reason string) (string, *operationItem) {
	return outcome, &operationItem{ID: op.ID, Kind: op.Kind, Subject: op.Subject, Outcome: outcome,
		Reason: &reason, RecordedAt: instant(time.Now()), Messages: []string{}}
}

// itemOf is a row in the contract's words. One without an end is pending while this process does it,
// and uncertain otherwise: whoever began it is gone.
func itemOf(id string, row *bridge.ActionRow, inFlight bool) *operationItem {
	var failure struct{ Kind string }
	_ = json.Unmarshal(row.Error, &failure)
	var request struct {
		Target    struct{ ID string }
		ToMessage string `json:"to_message_id"`
	}
	_ = json.Unmarshal(row.Request, &request)
	item := &operationItem{
		ID: id, Kind: row.Op, Reason: told(failure.Kind), RecordedAt: instant(row.CreatedAt),
		Authority: &authority{Kind: row.OwnerKind, ID: row.OwnerID, Generation: row.OwnerGeneration},
		Messages:  []string{},
	}
	switch row.Op {
	case "react":
		item.Subject = told(request.ToMessage)
	case "typing":
		item.Kind = "show_typing"
		fallthrough
	default:
		item.Subject = told(request.Target.ID)
	}
	switch row.State {
	case bridge.ActionConfirmed:
		item.Outcome = outcomeComplete
	case bridge.ActionRejected:
		item.Outcome = outcomeRejected
		if failure.Kind == outcomeUnsupported {
			item.Outcome = outcomeUnsupported
		}
	case bridge.ActionPrepared, bridge.ActionStarted:
		item.Outcome = outcomeUncertain
		if inFlight {
			item.Outcome = outcomePending
		}
	default:
		item.Outcome = outcomeUncertain
	}
	if len(row.PlatformRefs) > 0 {
		item.Messages = row.PlatformRefs
	} else if row.PlatformRef != nil && row.Op == "send" {
		item.Messages = []string{*row.PlatformRef}
	}
	if row.PlatformMS != nil && *row.PlatformMS > 0 {
		at := instant(time.UnixMilli(*row.PlatformMS))
		item.SentAt = &at
	}
	return item
}

// operation reads a record back, for the caller it was recorded for. A receipt is the bridge's own
// act, and nobody's to read.
func (p *Part) operation(w http.ResponseWriter, r *http.Request, caller Caller) {
	id := r.PathValue("id")
	if !contract.fits(contract.operationID, id) {
		badRequest(w)
		return
	}
	if p.Store == nil {
		p.read(w, r, "platform", "operations", outcomeUnavailable, nil)
		return
	}
	actionID := caller.actionID(id)
	inFlight := p.begun.has(actionID) // before the row: it may end in between
	row, err := p.Store.Get(r.Context(), actionID)
	if err != nil {
		slog.ErrorContext(r.Context(), "action store unavailable", "step", "read back")
		p.read(w, r, "platform", "operations", outcomeUnavailable, nil)
		return
	}
	if row == nil || row.OwnerKind == bridge.OwnerEventReceipt {
		p.read(w, r, "platform", "operations", outcomeNothing, nil)
		return
	}
	p.read(w, r, "platform", "operations", outcomeOK, itemOf(id, row, inFlight))
}

// begun is the operations this process is doing. A second one of an identity waits until the first
// is written down: only one of them may find it new.
type begun struct {
	mu  sync.Mutex
	now map[string]chan struct{} // closed once the identity is written down, or could not be
}

type entry struct {
	of    *begun
	id    string
	first bool
	done  sync.Once
	ch    chan struct{}
}

// enter is false when ctx ends first.
func (b *begun) enter(ctx context.Context, id string) (*entry, bool) {
	for {
		b.mu.Lock()
		held, there := b.now[id]
		if !there {
			if b.now == nil {
				b.now = map[string]chan struct{}{}
			}
			mine := &entry{of: b, id: id, first: true, ch: make(chan struct{})}
			b.now[id] = mine.ch
			b.mu.Unlock()
			return mine, true
		}
		b.mu.Unlock()
		select {
		case <-ctx.Done():
			return nil, false
		case <-held:
		}
		if b.has(id) {
			return &entry{of: b, id: id}, true
		}
	}
}

func (b *begun) has(id string) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	_, there := b.now[id]
	return there
}

// written lets the others see the record.
func (e *entry) written() {
	if e.first {
		e.done.Do(func() { close(e.ch) })
	}
}

func (e *entry) leave() {
	if !e.first {
		return
	}
	e.of.mu.Lock()
	delete(e.of.now, e.id)
	e.of.mu.Unlock()
	e.written()
}

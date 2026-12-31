package bridge

// The bridge_action store in Postgres (schema owned by migration 0141).
// Bridges own reservation/result writes; the app reads the same rows for
// recovery decisions and owner fencing reads bridge_work.generation.
//
// Idempotence (frozen contract):
//   - same action_id + same request_hash → the recorded result, replayed;
//   - same action_id + different request_hash → rejected (conflict), never
//     executed;
//   - state started|uncertain on replay → the current row, NOT a retry;
//   - confirmed is reused verbatim.
// A `prepared` row the previous process never finished resumes execution —
// that is exactly the recoverable crash the table exists for.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Action owner kinds (the CHECK constraint's closed set).
const (
	OwnerWork           = "work"
	OwnerEventReceipt   = "event_receipt"
	OwnerOTPChallenge   = "otp_challenge"
	OwnerLiveInvocation = "live_invocation"
)

// Action states (the CHECK constraint's closed set).
const (
	ActionPrepared  = "prepared"
	ActionStarted   = "started"
	ActionConfirmed = "confirmed"
	ActionRejected  = "rejected"
	ActionUncertain = "uncertain"
)

// ActionRow is one bridge_action row as the API and the app read it.
type ActionRow struct {
	ActionID        string
	OwnerKind       string
	OwnerID         string
	OwnerGeneration *int
	Op              string
	Request         json.RawMessage
	RequestHash     string
	State           string
	PlatformRef     *string
	PlatformRefs    []string
	PlatformMS      *int64
	Error           json.RawMessage // {"kind","message"} or NULL
	MessageID       *int64          // bound pending outbound audit row, if any
	CreatedAt       time.Time
}

// ReserveOutcome is what Reserve decided for one action_id.
type ReserveOutcome int

const (
	ReserveExecute  ReserveOutcome = iota // fresh reservation, or resume a `prepared`
	ReserveReplay                         // same request_hash: return the row, no call
	ReserveConflict                       // same action_id, different request_hash
)

// Act is one operation somebody asks for, as the ledger keeps it.
type Act struct {
	ID              string
	OwnerKind       string
	OwnerID         string
	OwnerGeneration *int
	Op              string
	// TargetID is the room, which the owner's authority is bound to.
	TargetID string
	Request  map[string]any
	// NotYet says that nothing can be done now: only what was begun before is told.
	NotYet bool
}

// BeginOutcome is what Begin decided for one act.
type BeginOutcome int

const (
	BeginExecute  BeginOutcome = iota // written down and started: do it now, once
	BeginReplay                       // begun before: return the row, no call
	BeginConflict                     // the identity was spent on something else
	BeginDenied                       // whoever asks has no authority for it; nothing is written
	BeginNotYet                       // nothing can be done now; nothing is written
)

// OwnerVerdict is the authority answer: OK plus the pending outbound audit
// row the action links (`bridge_action.message_id`), or Reason when denied.
type OwnerVerdict struct {
	OK        bool
	Reason    string
	MessageID *int64
}

// ActionStore is the bridge's side of bridge_action.
type ActionStore struct {
	pool       *pgxpool.Pool
	platform   string
	accountKey string
	// receiptIntents is the injectable journal-derived set: ids whose
	// journaled envelopes carry a FROZEN receipt intent — the producer
	// evidence an event_receipt owner must name. Nil means none: an
	// event_receipt owner then denies, never fabricates.
	receiptIntents func(ctx context.Context) (map[string]bool, error)
}

// NewActionStore connects (lazily) via the DATABASE_URL-style dsn.
func NewActionStore(ctx context.Context, dsn, platform, accountKey string) (*ActionStore, error) {
	pool, err := pgxpool.New(ctx, canonicalDSN(dsn))
	if err != nil {
		// Fixed words, because the driver's own can quote the password as a port.
		return nil, errors.New("the database address, or the sslrootcert file it names, cannot be read")
	}
	return &ActionStore{pool: pool, platform: platform, accountKey: accountKey}, nil
}

// canonicalDSN strips a "+driver" scheme qualifier — the canonical
// DATABASE_URL arrives as the app's SQLAlchemy string
// (postgresql+asyncpg://…), and pgx speaks the wire protocol, not
// dialects: it refuses a scheme it does not know outright.
func canonicalDSN(dsn string) string {
	i := strings.Index(dsn, "://")
	if i <= 0 {
		return dsn
	}
	scheme := dsn[:i]
	if j := strings.Index(scheme, "+"); j > 0 {
		return scheme[:j] + dsn[i:]
	}
	return dsn
}

// NewActionStorePool binds an existing pool (tests).
func NewActionStorePool(pool *pgxpool.Pool, platform, accountKey string) *ActionStore {
	return &ActionStore{pool: pool, platform: platform, accountKey: accountKey}
}

// SetReceiptIntents injects the journal-derived intent set — called per
// validation so intents captured after boot count (never a stale snapshot).
func (s *ActionStore) SetReceiptIntents(fn func(ctx context.Context) (map[string]bool, error)) {
	s.receiptIntents = fn
}

// storedRequest is what bridge_action.request persists and request_hash covers:
// an otp_challenge send's text is a credential that must not rest, and a hash of
// it would give its six-digit code back (Python/JS `stored_request`).
func storedRequest(ownerKind string, request json.RawMessage) json.RawMessage {
	if ownerKind != OwnerOTPChallenge {
		return request
	}
	var obj map[string]any
	if err := json.Unmarshal(request, &obj); err != nil {
		return request
	}
	if _, ok := obj["text"]; !ok {
		return request
	}
	obj["text"] = "[redacted]"
	out, err := json.Marshal(obj)
	if err != nil {
		return request
	}
	return out
}

// StoredRequestHash is RequestHash over what bridge_action keeps: for an
// otp_challenge send, the request with its text redacted. One challenge has
// one code and one send, so nothing needs the code to fence a reservation.
func StoredRequestHash(ownerKind string, canon json.RawMessage) (string, error) {
	var stored any
	if err := json.Unmarshal(storedRequest(ownerKind, canon), &stored); err != nil {
		return "", err
	}
	hash, _, err := RequestHash(stored)
	return hash, err
}

// Close releases the pool.
func (s *ActionStore) Close() { s.pool.Close() }

// RequestHash is the sha256 that binds a reservation to exactly one request.
// The request is canonicalized by re-marshaling through encoding/json (map
// keys sort, so equal requests hash equal).
func RequestHash(request any) (string, []byte, error) {
	raw, err := json.Marshal(request)
	if err != nil {
		return "", nil, err
	}
	var canonical any
	if err := json.Unmarshal(raw, &canonical); err != nil {
		return "", nil, err
	}
	canon, err := json.Marshal(canonical)
	if err != nil {
		return "", nil, err
	}
	sum := sha256.Sum256(canon)
	return hex.EncodeToString(sum[:]), canon, nil
}

var errValidOwner = errors.New("owner.kind must be one of work|event_receipt|otp_challenge|live_invocation")

func validOwnerKind(k string) bool {
	switch k {
	case OwnerWork, OwnerEventReceipt, OwnerOTPChallenge, OwnerLiveInvocation:
		return true
	}
	return false
}

// Reserve inserts the row or decides replay or conflict, in ONE statement, so two racing callers
// cannot both land a fresh reservation. A colliding row is held to the whole identity: platform,
// account, typed owner, op and request hash.
func (s *ActionStore) Reserve(ctx context.Context, actionID, ownerKind, ownerID string, ownerGeneration *int, op string, request json.RawMessage, requestHash string) (ReserveOutcome, *ActionRow, error) {
	if !validOwnerKind(ownerKind) || ownerID == "" {
		return ReserveConflict, nil, errValidOwner
	}
	tag, err := s.pool.Exec(ctx,
		`INSERT INTO bridge_action
		 (action_id, platform, account_key, owner_kind, owner_id, owner_generation, op, request, request_hash)
		 VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
		 ON CONFLICT (action_id) DO NOTHING`,
		actionID, s.platform, s.accountKey, ownerKind, ownerID, ownerGeneration, op,
		storedRequest(ownerKind, request), requestHash)
	if err != nil {
		return 0, nil, err
	}
	if tag.RowsAffected() == 1 {
		return ReserveExecute, &ActionRow{
			ActionID: actionID, OwnerKind: ownerKind, OwnerID: ownerID,
			OwnerGeneration: ownerGeneration, Op: op, Request: request,
			RequestHash: requestHash, State: ActionPrepared,
		}, nil
	}
	// The conflict could be OUR row or another tenant's: Get is scoped to
	// this platform+account, so a foreign row reads as a bare conflict.
	row, err := s.Get(ctx, actionID)
	if err != nil {
		return 0, nil, err
	}
	if row == nil {
		return ReserveConflict, nil, nil
	}
	if row.RequestHash != requestHash || row.OwnerKind != ownerKind ||
		row.OwnerID != ownerID || row.Op != op {
		return ReserveConflict, row, nil
	}
	if row.State == ActionPrepared {
		// A process died between reserve and start: resume it.
		return ReserveExecute, row, nil
	}
	return ReserveReplay, row, nil
}

// Begin checks whose work the act is and writes it down as started, in ONE transaction, as the
// Python bridges do (nora/platform/bridge/service.py): only one caller is told to execute, and an
// act whose authority ended since still reads as what became of it.
func (s *ActionStore) Begin(ctx context.Context, a Act) (outcome BeginOutcome, row *ActionRow, err error) {
	if !validOwnerKind(a.OwnerKind) || a.OwnerID == "" {
		return BeginDenied, nil, nil
	}
	_, request, err := RequestHash(a.Request)
	if err != nil {
		return 0, nil, err
	}
	hash, err := StoredRequestHash(a.OwnerKind, request)
	if err != nil {
		return 0, nil, err
	}
	err = pgx.BeginFunc(ctx, s.pool, func(tx pgx.Tx) error {
		verdict, err := s.validateOwner(ctx, tx, a.OwnerKind, a.OwnerID, a.OwnerGeneration, a.TargetID)
		if err != nil {
			return err
		}
		if verdict.OK && !a.NotYet {
			if _, err := tx.Exec(ctx,
				`INSERT INTO bridge_action
				 (action_id, platform, account_key, owner_kind, owner_id, owner_generation, op, request, request_hash)
				 VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
				 ON CONFLICT (action_id) DO NOTHING`,
				a.ID, s.platform, s.accountKey, a.OwnerKind, a.OwnerID, a.OwnerGeneration, a.Op,
				storedRequest(a.OwnerKind, request), hash); err != nil {
				return err
			}
			tag, err := tx.Exec(ctx,
				`UPDATE bridge_action SET state='started', started_at=now(), message_id=$9
				 WHERE action_id=$1 AND platform=$2 AND account_key=$3 AND state='prepared'
				   AND owner_kind=$4 AND owner_id=$5 AND owner_generation IS NOT DISTINCT FROM $6
				   AND op=$7 AND request_hash=$8`,
				a.ID, s.platform, s.accountKey, a.OwnerKind, a.OwnerID, a.OwnerGeneration, a.Op, hash,
				verdict.MessageID)
			if err != nil {
				return err
			}
			if tag.RowsAffected() == 1 {
				outcome = BeginExecute
				return nil
			}
		}
		if row, err = s.get(ctx, tx, a.ID); err != nil {
			return err
		}
		same := row != nil && row.RequestHash == hash && row.OwnerKind == a.OwnerKind &&
			row.OwnerID == a.OwnerID && row.Op == a.Op
		switch {
		case same && (verdict.OK && !a.NotYet || row.State != ActionPrepared):
			outcome = BeginReplay
		case verdict.OK && a.NotYet && (row == nil || same):
			outcome, row = BeginNotYet, nil
		case verdict.OK:
			outcome, row = BeginConflict, nil
		default:
			outcome, row = BeginDenied, nil
		}
		return nil
	})
	if err != nil {
		return 0, nil, err
	}
	return outcome, row, nil
}

// querier is what a read needs, whether of the pool or inside a transaction.
type querier interface {
	QueryRow(ctx context.Context, sql string, args ...any) pgx.Row
}

// Get reads one row OF THIS TENANT (platform + account), or nil. The action
// id alone is not an identity: a row another bridge owns must not be
// readable or finishable through this store.
func (s *ActionStore) Get(ctx context.Context, actionID string) (*ActionRow, error) {
	return s.get(ctx, s.pool, actionID)
}

func (s *ActionStore) get(ctx context.Context, q querier, actionID string) (*ActionRow, error) {
	var r ActionRow
	err := q.QueryRow(ctx,
		`SELECT action_id, owner_kind, owner_id, owner_generation, op, request, request_hash,
		        state, platform_ref, platform_refs, platform_ms, error, message_id, created_at
		 FROM bridge_action WHERE action_id=$1 AND platform=$2 AND account_key=$3`,
		actionID, s.platform, s.accountKey).
		Scan(&r.ActionID, &r.OwnerKind, &r.OwnerID, &r.OwnerGeneration, &r.Op,
			&r.Request, &r.RequestHash, &r.State, &r.PlatformRef, &r.PlatformRefs,
			&r.PlatformMS, &r.Error, &r.MessageID, &r.CreatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &r, nil
}

// UnfinishedSources returns the source_digest of every bridge_event for this platform and account
// whose recording in Nora is not over.
func (s *ActionStore) UnfinishedSources(ctx context.Context) (map[string]bool, error) {
	rows, err := s.pool.Query(ctx,
		`SELECT source_digest FROM bridge_event
		 WHERE platform=$1 AND account_key=$2
		   AND state NOT IN ('done', 'intentional_skip', 'failed_retained', 'uncertain')`,
		s.platform, s.accountKey)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := map[string]bool{}
	for rows.Next() {
		var digest string
		if err := rows.Scan(&digest); err != nil {
			return nil, err
		}
		out[digest] = true
	}
	return out, rows.Err()
}

// MarkStarted moves prepared → started (CAS, tenant-scoped; a false return
// means the row already moved on, which a caller treats as "do not
// double-execute"). `messageID` is the pending outbound audit row the
// authority check bound — persisted on the started transition so the
// action confirms the SAME messages row, never a second one.
func (s *ActionStore) MarkStarted(ctx context.Context, actionID string, messageID *int64) (bool, error) {
	tag, err := s.pool.Exec(ctx,
		`UPDATE bridge_action SET state='started', started_at=now(), message_id=$4
		 WHERE action_id=$1 AND platform=$2 AND account_key=$3 AND state='prepared'`,
		actionID, s.platform, s.accountKey, messageID)
	return tag.RowsAffected() == 1, err
}

// Finish writes how a started act ended (tenant-scoped); one that has ended
// already keeps its end. `uncertain` is a stored terminal too: the platform
// call may have landed and nobody may blind-retry it.
func (s *ActionStore) Finish(ctx context.Context, actionID, state, platformRef string, platformRefs []string, platformMS *int64, errKind, errMsg string) error {
	var errJSON any
	if errKind != "" {
		errJSON = map[string]any{"kind": errKind, "message": errMsg}
	}
	var ref any
	if platformRef != "" {
		ref = platformRef
	}
	var refs any
	if len(platformRefs) > 0 {
		b, _ := json.Marshal(platformRefs)
		refs = json.RawMessage(b)
	}
	_, err := s.pool.Exec(ctx,
		`UPDATE bridge_action SET state=$2, platform_ref=$3, platform_refs=$4,
		        platform_ms=$5, error=$6, completed_at=now()
		 WHERE action_id=$1 AND platform=$7 AND account_key=$8 AND state='started'`,
		actionID, state, ref, refs, platformMS, errJSON, s.platform, s.accountKey)
	return err
}

// The authority each kind of owner has, as nora/platform/bridge/actions.py::validate_owner reads it.
// What is denied answers OK=false; only a store that failed is an error.

// work: a row of this platform and account that is running, with its lease unexpired on the
// database's clock, the generation the caller names, and the conversation the act goes to. Pending
// or parked work is live and unclaimed, so it signs nothing.

// event_receipt: an event this bridge's journal holds with a frozen receipt intent, under any of its
// ids, that no terminal bridge_event row has revoked.

// otp_challenge: a real unexpired challenge of this platform and the pending outbound message tagged
// `otp-{id}`, whose id becomes bridge_action.message_id. live_invocation: the pending outbound
// message itself, of this platform and conversation.

// validateOwner binds an act's owner to its actual authority.
func (s *ActionStore) validateOwner(ctx context.Context, q querier, kind, id string, generation *int, targetID string) (*OwnerVerdict, error) {
	switch kind {
	case OwnerWork:
		if generation == nil {
			return &OwnerVerdict{Reason: "work owner must declare a generation"}, nil
		}
		var (
			gen        int
			state      string
			platform   string
			accountKey string
			convID     string
			payload    json.RawMessage
			leaseLive  *bool
		)
		err := q.QueryRow(ctx,
			`SELECT generation, state, platform, account_key, conversation_id,
			        payload, (leased_until > now()) AS lease_live
			 FROM bridge_work
			 WHERE (id::text=$1 OR ('w-'||id::text)=$1)
			   AND platform=$2 AND account_key=$3`,
			id, s.platform, s.accountKey).
			Scan(&gen, &state, &platform, &accountKey, &convID, &payload, &leaseLive)
		if errors.Is(err, pgx.ErrNoRows) {
			return &OwnerVerdict{Reason: "unknown work owner"}, nil
		}
		if err != nil {
			return nil, err
		}
		if convID != targetID {
			return &OwnerVerdict{Reason: "owner conversation mismatch"}, nil
		}
		if state != "running" {
			return &OwnerVerdict{Reason: "owner work is not running"}, nil
		}
		if gen != *generation {
			return &OwnerVerdict{Reason: "stale owner generation"}, nil
		}
		// The claim fence's second half: generation says WHICH claim, the
		// DB-clock lease says it is still ALIVE — a lease that lapsed before
		// the expire_leases sweep is still a dead owner.
		if leaseLive == nil || !*leaseLive {
			return &OwnerVerdict{Reason: "owner lease expired"}, nil
		}
		var p map[string]any
		if err := json.Unmarshal(payload, &p); err == nil {
			if tag, ok := p["tag_id"].(string); ok && tag != "" {
				mid, err := s.pendingOutbound(ctx, q, targetID, tag, nil)
				if err != nil {
					return nil, err
				}
				return &OwnerVerdict{OK: true, MessageID: mid}, nil
			}
		}
		return &OwnerVerdict{OK: true}, nil

	case OwnerEventReceipt:
		var intents map[string]bool
		if s.receiptIntents != nil {
			var err error
			intents, err = s.receiptIntents(ctx)
			if err != nil {
				return nil, err
			}
		}
		if !intents[id] {
			// Not in this bridge's journal with a frozen receipt intent —
			// an HTTP caller cannot mint receipt authority from nothing.
			return &OwnerVerdict{Reason: "no journaled receipt intent for owner"}, nil
		}
		// Later-phase revocation: an event row that already closed cannot
		// collect another receipt (canonical digest, direct id or live alias).
		var st string
		err := q.QueryRow(ctx,
			`SELECT e.state FROM bridge_event e
			 LEFT JOIN bridge_event_alias a ON a.event_ref = e.id
			 WHERE (e.source_digest = $1 OR e.id = $1 OR a.event_id = $1)
			   AND e.platform = $2 AND e.account_key = $3`,
			id, s.platform, s.accountKey).Scan(&st)
		if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return nil, err
		}
		if err == nil && st != "open" {
			return &OwnerVerdict{Reason: "receipt event is terminal"}, nil
		}
		return &OwnerVerdict{OK: true}, nil

	case OwnerOTPChallenge:
		var cid string
		if _, err := parseUUID(id); err != nil {
			return &OwnerVerdict{Reason: "malformed otp challenge owner id"}, nil
		}
		// The code must exist: a sender's otp_claim hash, or one recorded with the challenge.
		err := q.QueryRow(ctx,
			`SELECT c.challenge_id::text FROM otp_challenge c
			 WHERE c.challenge_id = $1::uuid AND c.platform = $2
			   AND c.expires_at > now()
			   AND (c.code_hash IS NOT NULL OR EXISTS (
			        SELECT 1 FROM otp_claim k
			         WHERE k.challenge_id = c.challenge_id AND k.code_hash IS NOT NULL))`,
			id, s.platform).Scan(&cid)
		if errors.Is(err, pgx.ErrNoRows) {
			return &OwnerVerdict{Reason: "unknown, expired or uncoded otp challenge owner"}, nil
		}
		if err != nil {
			return nil, err
		}
		mid, err := s.pendingOutbound(ctx, q, targetID, "otp-"+id, nil)
		if err != nil {
			return nil, err
		}
		if mid == nil {
			return &OwnerVerdict{Reason: "no pending outbound row for otp challenge"}, nil
		}
		return &OwnerVerdict{OK: true, MessageID: mid}, nil

	case OwnerLiveInvocation:
		if !isDigits(id) {
			return &OwnerVerdict{Reason: "malformed live invocation owner id"}, nil
		}
		var rowID int64
		if _, err := fmt.Sscan(id, &rowID); err != nil {
			return &OwnerVerdict{Reason: "malformed live invocation owner id"}, nil
		}
		mid, err := s.pendingOutbound(ctx, q, targetID, "", &rowID)
		if err != nil {
			return nil, err
		}
		if mid == nil {
			return &OwnerVerdict{Reason: "no pending outbound row for live invocation"}, nil
		}
		return &OwnerVerdict{OK: true, MessageID: mid}, nil
	}
	return &OwnerVerdict{Reason: "unknown owner kind"}, nil
}

// pendingOutbound is the committed pending outbound audit row an action
// confirms — by `otp-{challenge}`/payload tag or by direct row id — scoped
// to this platform and the action's target conversation.
func (s *ActionStore) pendingOutbound(ctx context.Context, q querier, conversationID, tagID string, rowID *int64) (*int64, error) {
	var id int64
	switch {
	case rowID != nil:
		err := q.QueryRow(ctx,
			`SELECT id FROM messages
			 WHERE is_nora = 1 AND delivery_status = 'pending'
			   AND platform = $1 AND conversation_id = $2 AND id = $3`,
			s.platform, conversationID, *rowID).Scan(&id)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil, nil
		}
		if err != nil {
			return nil, err
		}
		return &id, nil
	case tagID != "":
		err := q.QueryRow(ctx,
			`SELECT id FROM messages
			 WHERE is_nora = 1 AND delivery_status = 'pending'
			   AND platform = $1 AND conversation_id = $2
			   AND raw_json::jsonb ->> 'tag_id' = $3`,
			s.platform, conversationID, tagID).Scan(&id)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil, nil
		}
		if err != nil {
			return nil, err
		}
		return &id, nil
	}
	return nil, nil
}

// InAnotherRoom says whether Nora's transcript has the message in some room and not in this one. One
// it does not have at all is in no other room.
func (s *ActionStore) InAnotherRoom(ctx context.Context, messageID, room string) (bool, error) {
	var here, somewhere bool
	// A send of hers may be several messages, all in platform_message_ids_json. That column has no
	// index, so the room's rows are read, then all of hers: 70 ms together with 300,000 messages.
	const has = `(platform_message_id = $2 OR (is_nora = 1 AND platform_message_ids_json ? $2))`
	if err := s.pool.QueryRow(ctx, `SELECT EXISTS (SELECT FROM messages
		 WHERE platform = $1 AND conversation_id = $3 AND `+has+`)`,
		s.platform, messageID, room).Scan(&here); err != nil || here {
		return false, err
	}
	err := s.pool.QueryRow(ctx, `SELECT EXISTS (SELECT FROM messages
		 WHERE platform = $1 AND `+has+`)`, s.platform, messageID).Scan(&somewhere)
	return somewhere, err
}

// JournalReceiptIntents returns the per-call intent-set reader the action
// store injects: every journaled event envelope carrying a frozen `receipt`
// contributes its ids — the journaled event_id, the recomputed canonical
// alias under the CURRENT correlation key, and the unkeyed canonical
// digest — so an owner named under any of the three spellings resolves.
func JournalReceiptIntents(j *Journal, key []byte, keyVersion int) func(ctx context.Context) (map[string]bool, error) {
	return func(ctx context.Context) (map[string]bool, error) {
		records, _, err := j.Recover()
		if err != nil {
			return nil, err
		}
		intents := map[string]bool{}
		for _, raw := range records {
			var rec struct {
				Type     string    `json:"type"`
				Envelope *Envelope `json:"envelope"`
			}
			if err := json.Unmarshal(raw, &rec); err != nil ||
				rec.Type != recEvent || rec.Envelope == nil ||
				rec.Envelope.Receipt == nil {
				continue
			}
			env := rec.Envelope
			intents[env.EventID] = true
			intents[EventID(env.SourceKey, key, keyVersion)] = true
			intents[CanonicalDigest(env.SourceKey)] = true
		}
		return intents, nil
	}
}

var uuidShape = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)

func parseUUID(s string) (string, error) {
	if !uuidShape.MatchString(s) {
		return "", fmt.Errorf("not a uuid")
	}
	return s, nil
}

func isDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

// WorkGeneration reads bridge_work.generation for this tenant — kept for
// diagnostics; the authority check is validateOwner.
func (s *ActionStore) WorkGeneration(ctx context.Context, workID string) (int, bool, error) {
	var gen int
	err := s.pool.QueryRow(ctx,
		`SELECT generation FROM bridge_work
		 WHERE (id::text=$1 OR ('w-'||id::text)=$1)
		   AND platform=$2 AND account_key=$3`,
		workID, s.platform, s.accountKey).Scan(&gen)
	if errors.Is(err, pgx.ErrNoRows) {
		return 0, false, nil
	}
	if err != nil {
		return 0, false, err
	}
	return gen, true, nil
}

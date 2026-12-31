package main

import (
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"path/filepath"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/session"
	httptransport "instagram-bridge/internal/transport/http"
)

// durable is what capture and the record of operations need, built from the
// settings. Without actions, no operation is done and no receipt is sent.
type durable struct {
	journal    *bridge.Journal
	projection *bridge.ProjectionSource
	intake     *bridge.IntakeProducer
	custody    *bridge.Custody
	actions    *bridge.ActionStore
	metrics    *bridge.Metrics
	accountKey string
	key        []byte
	keyVersion int
}

// bridgeParts is the assembled program, short of its session and its port.
type bridgeParts struct {
	gateway *gateway.Bridge
	sink    *bridge.Sink
	part    *httptransport.Part
	social  *httptransport.Server
}

// wire assembles the layers: the gateway emits into the durable capture, and the HTTP surface sits
// on the use cases. The ledger of summonses lies in the session's own directory, so that a restart
// keeps it (docs/design/platform/instagram.md).
func wire(o gateway.Options, startedAt time.Time, comments app.CommentPolicy, d *durable, callers *httptransport.Callers) bridgeParts {
	sink := bridge.NewSink(d.sinkConfig())
	o.Sink = sink
	gw := gateway.NewBridge(o)
	svc := app.New(gw, gw, gw).WithComments(app.CommentOptions{
		Port:   gw,
		Ledger: session.NewLedger(o.Store),
		Policy: comments,
	}).WithLikes(gw)
	gw.SetSummonsRecorder(svc)
	sink.SetReceipt(func(ctx context.Context, room, messageID, emoji string) error {
		r, err := domain.ParseThreadFBID(room)
		if err != nil {
			return err
		}
		mid, err := domain.ParseMessageID(messageID)
		if err != nil {
			return err
		}
		_, err = svc.React(ctx, r, mid, emoji, false)
		return err
	})
	gw.UpstreamGate(sink.UpstreamOK)
	part := &httptransport.Part{
		App: svc, Callers: callers, Custody: d.custody, Metrics: d.metrics,
		NotCapturing: sink.NotCapturing, HandOver: sink.HandOverReport, StartedAt: startedAt,
		NotSetUp: func() bool { return !o.Store.HasCredential() },
	}
	if d.actions != nil { // a nil store in the interface would not be nil
		part.Store = d.actions
	}
	return bridgeParts{gateway: gw, sink: sink, part: part,
		social: httptransport.New(svc, d.metrics, startedAt)}
}

func (d *durable) sinkConfig() bridge.SinkConfig {
	c := bridge.SinkConfig{
		AccountKey: d.accountKey,
		Key:        d.key,
		KeyVersion: d.keyVersion,
		Journal:    d.journal,
		Projection: d.projection,
		Custody:    d.custody,
		Metrics:    d.metrics,
	}
	if d.intake != nil {
		c.Queue = d.intake
	}
	if d.actions != nil {
		c.Actions = d.actions
	}
	return c
}

// handler is the whole surface: Nora's API and the root to the callers it
// knows, and the social addresses to the two bearers they have.
func (b bridgeParts) handler(token, writeToken string) http.Handler {
	social := httptransport.RequireTokens(token, writeToken, b.social.Routes(), b.social.WriteRoutes())
	contract := b.part.Handler()
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if b.part.Serves(r.URL.Path) {
			contract.ServeHTTP(w, r)
			return
		}
		social.ServeHTTP(w, r)
	})
}

// durableFromEnv builds the durable half. Anything missing is an error, because a bridge that
// cannot keep what arrives must not start. The account key is opaque, never derived from a platform
// id at runtime. Without a credential on disk, intake may be absent until the platform is set up.
func durableFromEnv(journalPath, intakeURL, intakeCred string, requireIntake bool, dsn, projectionDir, accountKey, keyHex string, keyVersion int) (*durable, error) {
	var missing []string
	if journalPath == "" {
		missing = append(missing, "NORA_BRIDGE_JOURNAL")
	}
	if requireIntake {
		if intakeURL == "" {
			missing = append(missing, "NORA_BRIDGE_INTAKE_URL")
		}
		if intakeCred == "" {
			missing = append(missing, "NORA_BRIDGE_INTAKE_CREDENTIAL")
		}
	}
	if keyHex == "" {
		missing = append(missing, "NORA_BRIDGE_CORRELATION_KEY")
	}
	if len(missing) > 0 {
		return nil, fmt.Errorf("these are not set: %v", missing)
	}
	key, err := bridge.CorrelationKey(keyHex)
	if err != nil {
		return nil, err
	}
	j, err := bridge.OpenJournal(journalPath, 0)
	if err != nil {
		return nil, err
	}
	d := &durable{
		journal:    j,
		projection: bridge.NewProjectionSource(projectionDir, "instagram"),
		metrics:    bridge.NewMetrics(),
		accountKey: accountKey,
		key:        key,
		keyVersion: keyVersion,
	}
	custodyDir := filepath.Join(filepath.Dir(journalPath), "attachments")
	if d.custody, err = bridge.NewCustody(custodyDir); err != nil {
		return nil, err
	}
	if requireIntake || (intakeURL != "" && intakeCred != "") {
		spool := bridge.NewIntakeSpool(journalPath + ".intake")
		if d.intake, err = bridge.NewIntakeProducer(intakeURL, intakeCred, spool, nil); err != nil {
			return nil, err
		}
	}
	if dsn != "" {
		if d.actions, err = bridge.NewActionStore(context.Background(), dsn, "instagram", accountKey); err != nil {
			slog.Warn("action store unavailable; no operation is done", "error", err)
		} else {
			// Receipt authority binds to THIS bridge's journal — an
			// event_receipt owner names an event the journal holds with a
			// frozen receipt intent, under any of its three id spellings.
			d.actions.SetReceiptIntents(bridge.JournalReceiptIntents(j, key, keyVersion))
		}
	} else {
		slog.Warn("DATABASE_URL unset: no operation is done and receipts are journaled as skipped")
	}
	return d, nil
}

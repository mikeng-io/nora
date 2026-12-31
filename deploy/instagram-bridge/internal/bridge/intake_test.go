package bridge

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestNewIntakeProducerValidation(t *testing.T) {
	spool := NewIntakeSpool(filepath.Join(t.TempDir(), "j.intake"))
	if _, err := NewIntakeProducer("", "tok", spool, nil); err == nil {
		t.Fatal("expected missing URL error")
	}
	if _, err := NewIntakeProducer("http://nora:9110", "", spool, nil); err == nil {
		t.Fatal("expected missing credential error")
	}
	if _, err := NewIntakeProducer("ftp://nora:9110", "tok", spool, nil); err == nil {
		t.Fatal("expected scheme error")
	}
	p, err := NewIntakeProducer("http://nora:9110/", "tok", spool, nil)
	if err != nil {
		t.Fatal(err)
	}
	if p.submitURL != "http://nora:9110/v1/intake/operations" {
		t.Fatalf("submitURL = %q", p.submitURL)
	}
}

func TestSendableGuardsWireShape(t *testing.T) {
	if !Sendable([]byte(`{"event_id":"v1:a","body":"hi"}`), "v1:a") {
		t.Fatal("valid envelope rejected")
	}
	if Sendable([]byte(`{"event_id":"v1:a","body":"nul\u0000byte"}`), "v1:a") {
		t.Fatal("NUL byte accepted")
	}
	if Sendable([]byte(`{"event_id":"x"}`), strings.Repeat("x", 129)) {
		t.Fatal("oversized event id accepted")
	}
	deep := strings.Repeat(`{"a":`, 40) + `1` + strings.Repeat(`}`, 40)
	if Sendable([]byte(deep), "v1:deep") {
		t.Fatal("overly nested JSON accepted")
	}
}

func TestIntakeProducerHandOverRefusalSetAsideAndResend(t *testing.T) {
	var mu sync.Mutex
	status := http.StatusCreated
	respBody := `{"outcome":"complete","payload":{"event_id":"v1:canonical"}}`
	var seenAuth, seenPath string
	var seenReq map[string]any

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, _ := io.ReadAll(r.Body)
		mu.Lock()
		seenAuth = r.Header.Get("Authorization")
		seenPath = r.URL.Path
		_ = json.Unmarshal(raw, &seenReq)
		st, body := status, respBody
		mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(st)
		_, _ = w.Write([]byte(body))
	}))
	defer srv.Close()

	spool := NewIntakeSpool(filepath.Join(t.TempDir(), "j.intake"))
	p, err := NewIntakeProducer(srv.URL, "secret-tok", spool, srv.Client())
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()

	// Complete hand-over returns canonical id and clears any refusal.
	streamID, canon, err := p.Enqueue(ctx, []byte(`{"event_id":"v2:alias","source_key":"sk"}`), "sk", "v2:alias")
	if err != nil {
		t.Fatal(err)
	}
	if streamID != "intake" || canon != "v1:canonical" {
		t.Fatalf("got (%q, %q)", streamID, canon)
	}
	if seenAuth != "Bearer secret-tok" || seenPath != "/v1/intake/operations" || seenReq["kind"] != "event" || seenReq["id"] != "v2:alias" {
		t.Fatalf("unexpected request: auth=%q path=%q body=%v", seenAuth, seenPath, seenReq)
	}

	// Event rejection sets aside in spool and returns *EventSetAsideError.
	mu.Lock()
	status, respBody = http.StatusOK, `{"outcome":"rejected","payload":{"reason":"bad_envelope"}}`
	mu.Unlock()
	_, _, err = p.Enqueue(ctx, []byte(`{"event_id":"v1:bad","source_key":"sk2"}`), "sk2", "v1:bad")
	var aside *EventSetAsideError
	if !errors.As(err, &aside) || aside.Reason != "bad_envelope" {
		t.Fatalf("want EventSetAsideError(bad_envelope), got %v", err)
	}
	rep := p.Report(time.Now().UnixMilli())
	if rep.SetAside == nil || *rep.SetAside != 1 || rep.IntakeRefused != "" {
		t.Fatalf("unexpected report: %+v", rep)
	}

	// Installation refusal (401) returns *IntakeRefusedError without setting aside.
	mu.Lock()
	status, respBody = http.StatusUnauthorized, `{"error":"unauthorized"}`
	mu.Unlock()
	_, _, err = p.Enqueue(ctx, []byte(`{"event_id":"v1:auth","source_key":"sk3"}`), "sk3", "v1:auth")
	var refused *IntakeRefusedError
	if !errors.As(err, &refused) || refused.Reason != "not_signed_in" {
		t.Fatalf("want IntakeRefusedError(not_signed_in), got %v", err)
	}
	rep = p.Report(time.Now().UnixMilli())
	if rep.IntakeRefused != "not_signed_in" || rep.SetAside == nil || *rep.SetAside != 1 {
		t.Fatalf("unexpected report after 401: %+v", rep)
	}

	// Transient 503 returns *IntakeUnavailableError.
	mu.Lock()
	status, respBody = http.StatusServiceUnavailable, `down`
	mu.Unlock()
	_, _, err = p.Enqueue(ctx, []byte(`{"event_id":"v1:down","source_key":"sk4"}`), "sk4", "v1:down")
	var unavail *IntakeUnavailableError
	if !errors.As(err, &unavail) {
		t.Fatalf("want IntakeUnavailableError, got %v", err)
	}

	// Resend set-aside once operator writes resend marker and Nora accepts.
	if err := os.WriteFile(spool.ResendPath(), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	status, respBody = http.StatusCreated, `{"outcome":"complete","payload":{"event_id":"v1:bad"}}`
	mu.Unlock()
	p.ResendSetAside(ctx)
	entries, err := spool.SetAsideEntries()
	if err != nil || len(entries) != 0 {
		t.Fatalf("expected empty set-aside after resend, got %v (%v)", entries, err)
	}
	if _, err := os.Stat(spool.ResendPath()); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("resend marker not removed: %v", err)
	}
}

func TestIntakeSpoolUnwritableHoldsHeadAndPreservesUnreadableLines(t *testing.T) {
	// Point set-aside file at a directory so os.ReadFile / os.Rename fail even as root.
	dir := t.TempDir()
	spool := NewIntakeSpool(filepath.Join(dir, "j.intake"))
	if err := os.MkdirAll(spool.SetAsidePath(), 0o700); err != nil {
		t.Fatal(err)
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusRequestEntityTooLarge)
	}))
	defer srv.Close()
	p, err := NewIntakeProducer(srv.URL, "tok", spool, srv.Client())
	if err != nil {
		t.Fatal(err)
	}
	_, _, err = p.Enqueue(context.Background(), []byte(`{"event_id":"v1:big","source_key":"sk"}`), "sk", "v1:big")
	var aside *EventSetAsideError
	if errors.As(err, &aside) {
		t.Fatalf("unwritable spool must NOT return EventSetAsideError (would advance head): %v", err)
	}
	var unavail *IntakeUnavailableError
	if !errors.As(err, &unavail) {
		t.Fatalf("want IntakeUnavailableError when spool write fails, got %v", err)
	}
	if _, err := spool.SetAsideEnvelopes(); err == nil {
		t.Fatal("SetAsideEnvelopes must return read error so clearing fails closed")
	}

	// Corrupt lines in the spool file must be preserved as unreadable across SetAside rewrites.
	spool2 := NewIntakeSpool(filepath.Join(t.TempDir(), "j2.intake"))
	if err := os.WriteFile(spool2.SetAsidePath(), []byte("{not-json\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := spool2.SetAside([]byte(`{"event_id":"v1:ok"}`), "v1:ok", "broken", 1000); err != nil {
		t.Fatal(err)
	}
	reloaded := NewIntakeSpool(strings.TrimSuffix(spool2.SetAsidePath(), ".set-aside.jsonl"))
	entries, err := reloaded.SetAsideEntries()
	if err != nil {
		t.Fatal(err)
	}
	if len(entries) != 2 || entries[0].Unreadable != "{not-json" || entries[1].EventID != "v1:ok" {
		t.Fatalf("corrupt line dropped or mangled: %+v", entries)
	}
}

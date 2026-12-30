package bridge

// Hand the bridge's journal over to Nora's `intake` (`POST /v1/intake/operations`), the Go mirror
// of `nora/platform/bridge/intake.py`: one operation per event, refused events kept as evidence
// beside the journal, and installation refusals holding the journal in place.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

const (
	intakePostTimeout = 30 * time.Second
	maxEventIDChars   = 128
	maxWireNesting    = 32
)

var (
	installationReasons = map[string]bool{
		"unknown_version": true,
		"unknown_kind":    true,
	}
	refusedStatus = map[int]string{
		400: "unreadable",
		401: "not_signed_in",
		403: "refused",
		404: "not_served",
	}
	closedWord = regexp.MustCompile(`^[a-z0-9_]+$`)
)

// HandOverReport is what the bridge's health reports for its `hand-over` part: counts and a
// closed reason, never message content.
type HandOverReport struct {
	IntakeRefused         string
	SetAside              *int
	SetAsideOldestSeconds *float64
}

// EventSetAsideError says Nora refused this one event (never the installation) and the bridge
// kept it as evidence beside its journal so the head can move on.
type EventSetAsideError struct{ Reason string }

func (e *EventSetAsideError) Error() string { return "event set aside: " + e.Reason }

// IntakeRefusedError says Nora refused this bridge's installation (auth, version, kind, redirect);
// the journal head waits in place until the installation is mended.
type IntakeRefusedError struct{ Reason string }

func (e *IntakeRefusedError) Error() string { return "intake refused: " + e.Reason }

// IntakeUnavailableError says Nora did not answer cleanly (transport error, timeout, 5xx).
type IntakeUnavailableError struct{ Reason string }

func (e *IntakeUnavailableError) Error() string { return "intake unavailable: " + e.Reason }

// SetAsideEntry is one line in the spool's `.set-aside.jsonl` evidence file.
type SetAsideEntry struct {
	EventID    string          `json:"event_id,omitempty"`
	Reason     string          `json:"reason,omitempty"`
	AtMS       int64           `json:"at_ms,omitempty"`
	Envelope   json.RawMessage `json:"envelope,omitempty"`
	Unreadable string          `json:"unreadable,omitempty"`
}

// IntakeSpool keeps refused events beside the journal and watches for the operator's resend marker.
type IntakeSpool struct {
	setAsidePath string
	resendPath   string

	mu     sync.Mutex
	loaded bool
	held   []SetAsideEntry
}

// NewIntakeSpool binds the spool beside the journal (typically `journalPath + ".intake"`).
func NewIntakeSpool(base string) *IntakeSpool {
	return &IntakeSpool{
		setAsidePath: base + ".set-aside.jsonl",
		resendPath:   base + ".resend",
	}
}

// SetAsidePath is the evidence file where refused events rest.
func (s *IntakeSpool) SetAsidePath() string { return s.setAsidePath }

// ResendPath is the marker file the operator touches to retry every set-aside event.
func (s *IntakeSpool) ResendPath() string { return s.resendPath }

func (s *IntakeSpool) heldLocked() ([]SetAsideEntry, error) {
	if s.loaded {
		return s.held, nil
	}
	raw, err := os.ReadFile(s.setAsidePath)
	if errors.Is(err, os.ErrNotExist) {
		s.loaded = true
		s.held = nil
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var out []SetAsideEntry
	for _, line := range bytes.Split(raw, []byte("\n")) {
		trimmed := bytes.TrimSpace(line)
		if len(trimmed) == 0 {
			continue
		}
		var entry SetAsideEntry
		if err := json.Unmarshal(trimmed, &entry); err != nil {
			entry = SetAsideEntry{Unreadable: string(trimmed)}
		}
		out = append(out, entry)
	}
	s.held = out
	s.loaded = true
	return s.held, nil
}

// SetAside appends one refused event to the evidence file (durably fsynced) and memory cache.
func (s *IntakeSpool) SetAside(envelopeJSON []byte, eventID, reason string, atMS int64) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	held, err := s.heldLocked()
	if err != nil {
		return err
	}
	entry := SetAsideEntry{
		EventID:  eventID,
		Reason:   reason,
		AtMS:     atMS,
		Envelope: append(json.RawMessage(nil), envelopeJSON...),
	}
	next := append(append([]SetAsideEntry(nil), held...), entry)
	if err := s.writeLocked(next); err != nil {
		return err
	}
	s.held = next
	return nil
}

// SetAsideEntries returns a copy of all currently set-aside entries.
func (s *IntakeSpool) SetAsideEntries() ([]SetAsideEntry, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	held, err := s.heldLocked()
	if err != nil {
		return nil, err
	}
	out := make([]SetAsideEntry, len(held))
	copy(out, held)
	return out, nil
}

// SetAsideEnvelopes parses and returns every held envelope for clearing attachment protection.
// Returns any read error so clearing fails closed instead of dropping protected files.
func (s *IntakeSpool) SetAsideEnvelopes() ([]*Envelope, error) {
	entries, err := s.SetAsideEntries()
	if err != nil {
		return nil, err
	}
	var out []*Envelope
	for _, e := range entries {
		if len(e.Envelope) == 0 {
			continue
		}
		var env Envelope
		if json.Unmarshal(e.Envelope, &env) == nil && env.EventID != "" {
			out = append(out, &env)
		}
	}
	return out, nil
}

// KeepOnly atomically replaces the evidence file with `entries` (or removes it when empty).
func (s *IntakeSpool) KeepOnly(entries []SetAsideEntry) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(entries) == 0 {
		if err := os.Remove(s.setAsidePath); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
		s.held = nil
		s.loaded = true
		return nil
	}
	if err := s.writeLocked(entries); err != nil {
		return err
	}
	s.held = append([]SetAsideEntry(nil), entries...)
	s.loaded = true
	return nil
}

func (s *IntakeSpool) writeLocked(entries []SetAsideEntry) error {
	if err := os.MkdirAll(filepath.Dir(s.setAsidePath), 0o700); err != nil {
		return err
	}
	var buf bytes.Buffer
	for _, e := range entries {
		line, err := json.Marshal(e)
		if err != nil {
			return err
		}
		buf.Write(line)
		buf.WriteByte('\n')
	}
	tmp := s.setAsidePath + ".tmp"
	f, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	if _, err := f.Write(buf.Bytes()); err != nil {
		_ = f.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err := syncFile(f); err != nil {
		_ = f.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return os.Rename(tmp, s.setAsidePath)
}

// Report returns the set-aside count and oldest age in seconds; both nil if the disk will not say.
func (s *IntakeSpool) Report(nowMS int64) (*int, *float64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	held, err := s.heldLocked()
	if err != nil {
		return nil, nil
	}
	count := len(held)
	if count == 0 {
		return &count, nil
	}
	oldest := nowMS
	for _, e := range held {
		at := e.AtMS
		if at == 0 {
			at = nowMS
		}
		if at < oldest {
			oldest = at
		}
	}
	age := math.Max(0, float64(nowMS-oldest)) / 1000.0
	return &count, &age
}

// Sendable says whether Nora's intake door can read this event at all: valid id length, valid
// UTF-8, no NUL bytes, bounded JSON nesting, and int64-bounded numbers.
func Sendable(envelopeJSON []byte, eventID string) bool {
	if len(eventID) == 0 || len(eventID) > maxEventIDChars {
		return false
	}
	if !utf8.Valid(envelopeJSON) {
		return false
	}
	dec := json.NewDecoder(bytes.NewReader(envelopeJSON))
	dec.UseNumber()
	var parsed any
	if err := dec.Decode(&parsed); err != nil {
		return false
	}
	return wireOK(parsed, 1)
}

func wireOK(v any, depth int) bool {
	switch val := v.(type) {
	case nil, bool:
		return true
	case string:
		return utf8.ValidString(val) && !strings.ContainsRune(val, '\x00')
	case json.Number:
		s := val.String()
		if !strings.ContainsAny(s, ".eE") {
			_, err := val.Int64()
			return err == nil
		}
		f, err := val.Float64()
		return err == nil && !math.IsNaN(f) && !math.IsInf(f, 0)
	case []any:
		if depth > maxWireNesting {
			return false
		}
		for _, el := range val {
			if !wireOK(el, depth+1) {
				return false
			}
		}
		return true
	case map[string]any:
		if depth > maxWireNesting {
			return false
		}
		for k, el := range val {
			if !utf8.ValidString(k) || strings.ContainsRune(k, '\x00') {
				return false
			}
			if !wireOK(el, depth+1) {
				return false
			}
		}
		return true
	default:
		return false
	}
}

// IntakeProducer posts envelopes to Nora's private door `POST /v1/intake/operations`.
type IntakeProducer struct {
	submitURL  string
	credential string
	spool      *IntakeSpool
	client     *http.Client

	mu      sync.Mutex
	refused string
}

// NewIntakeProducer validates the intake URL and credential and returns a producer.
func NewIntakeProducer(rawURL, credential string, spool *IntakeSpool, client *http.Client) (*IntakeProducer, error) {
	trimmedURL := strings.TrimSpace(rawURL)
	trimmedCred := strings.TrimSpace(credential)
	if trimmedURL == "" {
		return nil, errors.New("NORA_BRIDGE_INTAKE_URL is not set")
	}
	if trimmedCred == "" {
		return nil, errors.New("NORA_BRIDGE_INTAKE_CREDENTIAL is not set")
	}
	parsed, err := url.Parse(trimmedURL)
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return nil, errors.New("NORA_BRIDGE_INTAKE_URL must be an http or https URL")
	}
	if client == nil {
		client = &http.Client{
			Timeout: intakePostTimeout,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		}
	}
	return &IntakeProducer{
		submitURL:  strings.TrimRight(trimmedURL, "/") + "/v1/intake/operations",
		credential: trimmedCred,
		spool:      spool,
		client:     client,
	}, nil
}

// Spool returns the producer's set-aside spool.
func (p *IntakeProducer) Spool() *IntakeSpool { return p.spool }

func (p *IntakeProducer) refuse(why string) error {
	p.mu.Lock()
	changed := p.refused != why
	p.refused = why
	p.mu.Unlock()
	if changed {
		slog.Error("intake refused this bridge; keeping its journal", "reason", why)
	}
	return &IntakeRefusedError{Reason: why}
}

func (p *IntakeProducer) clearRefused() {
	p.mu.Lock()
	p.refused = ""
	p.mu.Unlock()
}

type intakeAnswer struct {
	Outcome string         `json:"outcome"`
	Payload map[string]any `json:"payload"`
}

func (p *IntakeProducer) post(ctx context.Context, envelopeJSON []byte, eventID string) (int, *intakeAnswer, error) {
	body, err := json.Marshal(struct {
		ID       string          `json:"id"`
		Kind     string          `json:"kind"`
		Envelope json.RawMessage `json:"envelope"`
	}{
		ID:       eventID,
		Kind:     "event",
		Envelope: json.RawMessage(envelopeJSON),
	})
	if err != nil {
		return 0, nil, &EventSetAsideError{Reason: "broken"}
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, p.submitURL, bytes.NewReader(body))
	if err != nil {
		return 0, nil, &IntakeUnavailableError{Reason: errClass(err)}
	}
	req.Header.Set("Authorization", "Bearer "+p.credential)
	req.Header.Set("Content-Type", "application/json")
	resp, err := p.client.Do(req)
	if err != nil {
		return 0, nil, &IntakeUnavailableError{Reason: errClass(err)}
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	var ans intakeAnswer
	if err := json.Unmarshal(raw, &ans); err != nil {
		return resp.StatusCode, nil, nil
	}
	return resp.StatusCode, &ans, nil
}

// HandOver sends one envelope to Nora and returns the canonical event id once durable.
func (p *IntakeProducer) HandOver(ctx context.Context, envelopeJSON []byte, eventID string) (string, error) {
	if !Sendable(envelopeJSON, eventID) {
		return "", &EventSetAsideError{Reason: "broken"}
	}
	status, ans, err := p.post(ctx, envelopeJSON, eventID)
	if err != nil {
		return "", err
	}
	if status >= 300 && status < 400 {
		return "", p.refuse("redirected")
	}
	if status == 413 {
		return "", &EventSetAsideError{Reason: "too_large"}
	}
	if why, ok := refusedStatus[status]; ok {
		return "", p.refuse(why)
	}
	outcome := ""
	if ans != nil {
		outcome = ans.Outcome
	}
	switch outcome {
	case "complete":
		canonical, _ := ans.Payload["event_id"].(string)
		if canonical == "" {
			return "", &IntakeUnavailableError{Reason: "complete without an event id"}
		}
		p.clearRefused()
		return canonical, nil
	case "rejected":
		reason, _ := ans.Payload["reason"].(string)
		if reason == "" {
			reason = "rejected"
		}
		if installationReasons[reason] {
			return "", p.refuse(reason)
		}
		return "", &EventSetAsideError{Reason: reason}
	case "denied":
		return "", p.refuse("denied")
	default:
		if outcome != "" {
			return "", &IntakeUnavailableError{Reason: outcome}
		}
		return "", &IntakeUnavailableError{Reason: fmt.Sprintf("http_%d", status)}
	}
}

// Enqueue implements Enqueuer: hands the event over to Nora, setting aside refused individual
// events into the spool before returning *EventSetAsideError.
func (p *IntakeProducer) Enqueue(ctx context.Context, envelopeJSON []byte, _ string, eventID string) (string, string, error) {
	canonical, err := p.HandOver(ctx, envelopeJSON, eventID)
	if err != nil {
		var aside *EventSetAsideError
		if errors.As(err, &aside) && p.spool != nil {
			if serr := p.spool.SetAside(envelopeJSON, eventID, aside.Reason, time.Now().UnixMilli()); serr != nil {
				slog.Error("failed to persist set-aside event; holding journal head", "error", errClass(serr))
				return "", "", &IntakeUnavailableError{Reason: "set_aside_write_failed"}
			}
			slog.Warn("intake set an event aside", "reason", aside.Reason)
		}
		return "", "", err
	}
	return "intake", canonical, nil
}

// ResendSetAside retries every event in the set-aside spool when the operator's resend marker exists.
func (p *IntakeProducer) ResendSetAside(ctx context.Context) {
	if p.spool == nil {
		return
	}
	if _, err := os.Stat(p.spool.resendPath); err != nil {
		return
	}
	entries, err := p.spool.SetAsideEntries()
	if err != nil {
		return
	}
	var kept []SetAsideEntry
	for i, entry := range entries {
		if len(entry.Envelope) == 0 || entry.EventID == "" {
			kept = append(kept, entry)
			continue
		}
		_, err := p.HandOver(ctx, entry.Envelope, entry.EventID)
		if err == nil {
			continue
		}
		var aside *EventSetAsideError
		if errors.As(err, &aside) {
			entry.Reason = aside.Reason
			kept = append(kept, entry)
			continue
		}
		// Installation refusal or transport unavailability: keep remaining and stop.
		_ = p.spool.KeepOnly(append(kept, entries[i:]...))
		return
	}
	_ = p.spool.KeepOnly(kept)
	_ = os.Remove(p.spool.resendPath)
}

// Report returns the closed health summary for `hand-over`.
func (p *IntakeProducer) Report(nowMS int64) HandOverReport {
	p.mu.Lock()
	refused := p.refused
	p.mu.Unlock()
	if refused != "" && !closedWord.MatchString(refused) {
		refused = "refused"
	}
	var count *int
	var oldest *float64
	if p.spool != nil {
		count, oldest = p.spool.Report(nowMS)
	}
	return HandOverReport{
		IntakeRefused:         refused,
		SetAside:              count,
		SetAsideOldestSeconds: oldest,
	}
}

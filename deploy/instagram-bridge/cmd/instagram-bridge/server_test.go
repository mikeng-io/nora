package main

// What /health says of the session, to the social poller and the session probe.

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"instagram-bridge/internal/domain"
)

// --- /health ------------------------------------------------------------------

// The single most important assertion about /health: it is 200 even when the
// account is checkpointed. A non-200 would make the container healthcheck flap
// on an ordinary Instagram captcha and restart a process whose restart fixes
// nothing — an ERROR reading as a dead bridge.
func TestHealthIs200InEverySessionState(t *testing.T) {
	for _, state := range []domain.SessionState{domain.StateAuthenticated, domain.StateCheckpointed, domain.StateLoggedOut} {
		b := newTestBridge(t, &fakeIG{}, withState(state, "because"))
		req := httptest.NewRequest(http.MethodGet, "/health", nil)
		rec := httptest.NewRecorder()
		b.routes().ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("session %q: /health answered %d, want 200", state, rec.Code)
		}
		var body map[string]any
		if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
			t.Fatal(err)
		}
		if body["session"] != string(state) {
			t.Errorf("session reported as %v, want %q", body["session"], state)
		}
		// The contract's four fields, by name.
		for _, key := range []string{"ok", "session", "connected", "seq"} {
			if _, ok := body[key]; !ok {
				t.Errorf("session %q: /health is missing %q", state, key)
			}
		}
	}
}

func TestHealthCarriesOwnIdentity(t *testing.T) {
	b := newTestBridge(t, &fakeIG{})
	req := httptest.NewRequest(http.MethodGet, "/health", nil)
	rec := httptest.NewRecorder()
	b.routes().ServeHTTP(rec, req)
	var body healthBody
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	// This is the number "was I tagged?" compares against. Publishing it means
	// the adapter can check its config against the live session instead of
	// trusting a value that may silently have drifted.
	if body.Self.FBID != "18247361241432477" {
		t.Errorf("self.fbid = %q", body.Self.FBID)
	}
	if body.Self.IGID != "79597894900" {
		t.Errorf("self.igid = %q", body.Self.IGID)
	}
}

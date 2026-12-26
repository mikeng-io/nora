package main

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"instagram-bridge/internal/domain"
)

// Ids are parsed at the HTTP edge, before the session gate: what a caller must fix
// first is its own request, and a malformed id never reaches Instagram.
func TestAMalformedIDIs400EvenWhileCheckpointed(t *testing.T) {
	for _, state := range []domain.SessionState{domain.StateCheckpointed, domain.StateLoggedOut} {
		f := &fakeIG{}
		b := newTestBridge(t, f, withState(state, "challenge required"))
		for _, path := range []string{"/accounts/not_a_number", "/accounts/not_a_number/story", "/accounts/not_a_number/items"} {
			rec := httptest.NewRecorder()
			b.routes().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, path, nil))
			if rec.Code != http.StatusBadRequest {
				t.Errorf("session %q: GET %s answered %d, want 400", state, path, rec.Code)
			}
		}
		if f.Fetches != 0 || len(f.ProfileIGIDs) != 0 || len(f.DocRequests) != 0 {
			t.Errorf("session %q: a request reached Instagram while checkpointed", state)
		}
	}
}

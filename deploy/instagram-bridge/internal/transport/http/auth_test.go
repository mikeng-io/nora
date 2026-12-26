package httptransport

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"instagram-bridge/internal/bridge"
)

func TestRequireTokenProtectsHealthToo(t *testing.T) {
	h := RequireToken("s3cret")(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/health", nil))
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("health without token = %d, want 401", rec.Code)
	}
}

func TestRequireTokenRejectsMissingAndWrong(t *testing.T) {
	h := RequireToken("s3cret")(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	for _, header := range []string{"", "Bearer wrong", "s3cret"} {
		req := httptest.NewRequest(http.MethodGet, "/accounts", nil)
		if header != "" {
			req.Header.Set("Authorization", header)
		}
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusUnauthorized {
			t.Fatalf("Authorization %q = %d, want 401", header, rec.Code)
		}
	}
}

func TestRequireTokenAcceptsTheBearer(t *testing.T) {
	h := RequireToken("s3cret")(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	for _, path := range []string{"/accounts", "/health"} {
		req := httptest.NewRequest(http.MethodGet, path, nil)
		req.Header.Set("Authorization", "Bearer s3cret")
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusNoContent {
			t.Fatalf("authorized %s = %d, want 204", path, rec.Code)
		}
	}
}

func TestRequireTokenFailsClosedWithoutConfiguration(t *testing.T) {
	h := RequireToken("")(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/health", nil))
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("unconfigured = %d, want 503", rec.Code)
	}
}

// Each bearer opens its own surface and nothing of the other's. The social write bridge
// (nora/infra/social/write_backend.py) reads 401 as a wrong bearer and 404 as a missing route.
func TestEachBearerOpensOnlyItsOwnRoutes(t *testing.T) {
	const shared, write = "shared-bearer", "write-bearer"
	surface := func(name string) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.Header().Set("Surface", name) })
	}
	for name, tc := range map[string]struct {
		write, header, surface string
		status                 int
	}{
		"shared":                           {write, "Bearer " + shared, "all", http.StatusOK},
		"write":                            {write, "Bearer " + write, "social", http.StatusOK},
		"neither":                          {write, "Bearer wrong", "", http.StatusUnauthorized},
		"none":                             {write, "", "", http.StatusUnauthorized},
		"empty, no write bearer":           {"", "Bearer ", "", http.StatusUnauthorized},
		"shared, no write bearer":          {"", "Bearer " + shared, "all", http.StatusOK},
		"shared given as the write bearer": {shared, "Bearer " + shared, "all", http.StatusOK},
	} {
		h := RequireTokens(shared, tc.write, surface("all"), surface("social"))
		req := httptest.NewRequest(http.MethodPost, "/social/actions", nil)
		req.Header.Set("Authorization", tc.header)
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != tc.status || rec.Header().Get("Surface") != tc.surface {
			t.Errorf("%s: %d on %q, want %d on %q", name, rec.Code, rec.Header().Get("Surface"), tc.status, tc.surface)
		}
	}
}

func TestTheTwoSurfacesShareNoRoute(t *testing.T) {
	srv := New(nil, bridge.NewMetrics(), time.Now())
	for _, route := range [][2]string{
		{http.MethodPost, "/social/actions"}, {http.MethodGet, "/social/state"}, {http.MethodGet, "/social/requests"},
	} {
		rec := httptest.NewRecorder()
		srv.Routes().ServeHTTP(rec, httptest.NewRequest(route[0], route[1], nil))
		if rec.Code != http.StatusNotFound {
			t.Errorf("the shared surface answers %s %s with %d", route[0], route[1], rec.Code)
		}
	}
	for _, route := range [][2]string{
		{http.MethodGet, "/health"}, {http.MethodGet, "/accounts"}, {http.MethodGet, "/mentions"},
		{http.MethodPost, "/posts/ABC/comments"}, {http.MethodGet, "/posts/ABC/comments"},
		{http.MethodPost, "/v1/reads"}, {http.MethodGet, "/social/requests"},
	} {
		rec := httptest.NewRecorder()
		srv.WriteRoutes().ServeHTTP(rec, httptest.NewRequest(route[0], route[1], nil))
		if rec.Code != http.StatusNotFound {
			t.Errorf("the write surface answers %s %s with %d", route[0], route[1], rec.Code)
		}
	}
}

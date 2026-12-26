package instameow

// What the library does with a request by itself, seen from below it: its own client, over its own
// transport, to a server of ours in place of Instagram's.

import (
	"context"
	"crypto/tls"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"slices"
	"sync"
	"testing"
	"time"

	"instagram-bridge/internal/domain"

	"github.com/rs/zerolog"
	"go.mau.fi/mautrix-meta/pkg/instameow"
	"go.mau.fi/mautrix-meta/pkg/messagix/cookies"
	"go.mau.fi/mautrix-meta/pkg/messagix/types"
	"go.mau.fi/util/exhttp"
)

const (
	acceptedBody = `{"data":{"xig_direct_text_send_with_slide_messaging_response":{"message_id":"mid.$sent","id":"mid.$sent"}}}`
	refusedBody  = `{"errors":[{"message":"refused","code":1}]}`
)

// answering serves `answers` in order, and says how often it was asked.
func answering(t *testing.T, http2 bool, answers ...http.HandlerFunc) (*instameow.Client, func() []string) {
	t.Helper()
	var mu sync.Mutex
	var ids []string
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = r.ParseForm()
		if http2 != (r.ProtoMajor == 2) {
			t.Errorf("asked over %s", r.Proto)
		}
		mu.Lock()
		at := len(ids)
		ids = append(ids, r.Form.Get("variables"))
		mu.Unlock()
		if at < len(answers) {
			answers[at](w, r)
		}
	}))
	server.EnableHTTP2 = http2
	server.StartTLS()
	t.Cleanup(server.Close)
	settings := exhttp.ClientSettings{TLSConfig: &tls.Config{InsecureSkipVerify: true}, DisableHTTP2: !http2}.WithDial(
		func(ctx context.Context, network, _ string) (net.Conn, error) {
			return (&net.Dialer{}).DialContext(ctx, network, server.Listener.Addr().String())
		})
	jar := &cookies.Cookies{Platform: types.Instagram}
	jar.UpdateValues(map[cookies.MetaCookieName]string{})
	client := instameow.NewClient(instameow.ClientParams{Cookies: jar, Log: zerolog.Nop(), Settings: settings})
	client.GetHTTP().HTTP.Timeout = 500 * time.Millisecond // a silence is over after this, not after 20 s
	return client, func() []string {
		mu.Lock()
		defer mu.Unlock()
		return slices.Clone(ids)
	}
}

func says(status int, body string) http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}
}

func silence(_ http.ResponseWriter, r *http.Request) { <-r.Context().Done() }

// The library waits 3 s before it repeats, so all of these run beside each other.
func TestARefusalAfterARepeatIsMarked(t *testing.T) {
	challenge := func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "https://www.instagram.com/challenge/", http.StatusFound)
	}
	for name, c := range map[string]struct {
		answers  []http.HandlerFunc
		sent     bool
		repeated bool
		kind     error
	}{
		"accepted":                {[]http.HandlerFunc{says(200, acceptedBody)}, true, false, nil},
		"refused":                 {[]http.HandlerFunc{says(200, refusedBody)}, false, false, domain.ErrUpstreamRejected},
		"a challenge":             {[]http.HandlerFunc{challenge}, false, false, domain.ErrNeedsHuman},
		"502, then refused":       {[]http.HandlerFunc{says(502, ""), says(200, refusedBody)}, false, true, domain.ErrUpstreamRejected},
		"502, then a challenge":   {[]http.HandlerFunc{says(502, ""), challenge}, false, true, domain.ErrNeedsHuman},
		"a silence, then refused": {[]http.HandlerFunc{silence, says(200, refusedBody)}, false, true, domain.ErrUpstreamRejected},
		"502, then accepted":      {[]http.HandlerFunc{says(502, ""), says(200, acceptedBody)}, true, false, nil},
	} {
		for _, http2 := range []bool{false, true} {
			t.Run(name, func(t *testing.T) {
				t.Parallel()
				client, asked := answering(t, http2, c.answers...)
				sent, err := sendText(t.Context(), client, threadShort, "hi", nil, "")
				ids := asked()
				if len(ids) != len(c.answers) || slices.Contains(ids, "") || len(slices.Compact(ids)) != 1 {
					t.Errorf("%d requests with %d identities", len(asked()), len(ids))
				}
				if c.sent != (err == nil) || (c.sent && sent.ID != "mid.$sent") {
					t.Fatalf("sent %+v, %v", sent, err)
				}
				if errors.Is(err, domain.ErrRepeated) != c.repeated || (c.kind != nil && !errors.Is(err, c.kind)) {
					t.Errorf("%v: repeated %v, want %v and %v", err, errors.Is(err, domain.ErrRepeated), c.repeated, c.kind)
				}
			})
		}
	}
}

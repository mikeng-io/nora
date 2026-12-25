package instameow

import (
	"errors"
	"strings"
	"testing"

	"instagram-bridge/internal/domain"
	"instagram-bridge/internal/gateway/instameow/fakeig"

	"go.mau.fi/mautrix-meta/pkg/messagix/cookies"
	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
	"go.mau.fi/mautrix-meta/pkg/messagix/types"
	"go.mau.fi/util/exhttp"
)

// A like over the library's own HTTP client: a followed redirect would send it twice, or its
// tokens to another host.
func TestALikeIsSentOnceAndFollowsNoRedirect(t *testing.T) {
	for name, tc := range map[string]struct {
		status int
		to     string
		human  bool
	}{
		"taken":        {},
		"to the login": {302, "/accounts/login/", true},
		"same host":    {307, "/api/graphql", false},
		"another host": {308, "https://elsewhere.example/", false},
	} {
		t.Run(name, func(t *testing.T) {
			parent := docsParent{jar: &cookies.Cookies{Platform: types.Instagram}}
			h := httpclient.NewHTTPClient(parent, httpclient.NewConfigs(parent), exhttp.ClientSettings{})
			rt := &recordingTransport{answer: fakeig.LikedJSON, redirect: tc.status, to: tc.to}
			h.HTTP.Transport = rt
			code, err := domain.ParseShortcode(fakeig.CarouselShortcode)
			if err != nil {
				t.Fatal(err)
			}
			media, err := code.MediaID()
			if err != nil {
				t.Fatal(err)
			}
			err = setLiked(t.Context(), sessionDocs{h: h, actor: "1001"}, likeDoc("91"), media, "1001", postReferer(media))
			if (err == nil) != (tc.status == 0) || errors.Is(err, domain.ErrNeedsHuman) != tc.human ||
				errors.Is(err, domain.ErrNotPosted) {
				t.Errorf("err = %v", err)
			}
			if len(rt.reqs) != 1 || !strings.Contains(rt.bodies[0], "av=1001") {
				t.Errorf("%d requests, want one as the account itself", len(rt.reqs))
			}
		})
	}
}

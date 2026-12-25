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

// An act over the library's own HTTP client: a followed redirect would send it twice, or its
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

// Each of the bridge's own acts is marked as the account's own, which is what keeps it from being
// sent again after a redirect.
func TestEveryActOfTheBridgeIsSentOnceAsTheAccountItself(t *testing.T) {
	media, err := domain.MediaID{}, error(nil)
	if code, codeErr := domain.ParseShortcode(fakeig.CarouselShortcode); codeErr == nil {
		media, err = code.MediaID()
	}
	if err != nil {
		t.Fatal(err)
	}
	account := mustIGID(t, fakeig.StoryIGID)
	for name, act := range map[string]func(*Bridge) error{
		"like":    func(b *Bridge) error { return b.SetLiked(t.Context(), domain.LikeTarget{Media: media}, true) },
		"follow":  func(b *Bridge) error { return b.Follow(t.Context(), account) },
		"comment": func(b *Bridge) error { return b.CommentOn(t.Context(), media, "synthetic words") },
	} {
		t.Run(name, func(t *testing.T) {
			parent := docsParent{jar: &cookies.Cookies{Platform: types.Instagram}}
			h := httpclient.NewHTTPClient(parent, httpclient.NewConfigs(parent), exhttp.ClientSettings{})
			rt := &recordingTransport{redirect: 307, to: "/api/graphql"}
			h.HTTP.Transport = rt
			b := NewBridge(Options{Client: &fakeIG{}, DocIssuer: sessionDocs{h: h},
				Self: domain.Self{FBID: "1001"}, Docs: QueryDocs{Like: "91", Follow: "95", Comment: "96"}})
			if err := act(b); err == nil || errors.Is(err, domain.ErrNotPosted) {
				t.Errorf("err = %v", err)
			}
			if len(rt.reqs) != 1 || !strings.Contains(rt.bodies[0], "av=1001") {
				t.Errorf("%d requests, want one as the account itself", len(rt.reqs))
			}
		})
	}
}

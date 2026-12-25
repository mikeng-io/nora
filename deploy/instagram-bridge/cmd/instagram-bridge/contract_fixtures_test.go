package main

// Every body Nora's social client reads, pinned as files BOTH sides read. Each fixture is GENERATED
// by the real handler over the fakes of this package, so a changed body, status or envelope fails
// here first, and the committed fixture it forces is what the Python tests then read.

// Messaging has no fixture here: the one examination (tests/README.md) holds the bridge to Nora's
// `platform` contract. Every value is SYNTHETIC, in the ranges `identity.example.toml` uses, never
// copied from a live account.

// After an intended change, from deploy/instagram-bridge, and then review the diff:
//
//	go test ./cmd/instagram-bridge -run TestContractFixtures -update

import (
	"bytes"
	"cmp"
	"encoding/json"
	"flag"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"strings"
	"testing"

	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/gateway/instameow/fakeig"

	"go.mau.fi/mautrix-meta/pkg/instameow/slidetypes"
	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
	"go.mau.fi/mautrix-meta/pkg/messagix/types"
)

var updateFixtures = flag.Bool("update", false,
	"rewrite tests/fixtures/instagram_bridge from the handlers")

// fixtureDir is the repository's shared fixture directory, relative to this
// package (cmd/instagram-bridge).
const fixtureDir = "../../../../tests/fixtures/instagram_bridge"

// skipOutsideTheRepo skips the fixture checks in ONE place only: the image
// build, whose context is this directory, so `tests/fixtures` is not in it.
// The Dockerfile says so explicitly with IG_BRIDGE_IMAGE_BUILD=1; anywhere
// else a missing fixture directory is still a failure, never a skip.
func skipOutsideTheRepo(t *testing.T) {
	t.Helper()
	if *updateFixtures || os.Getenv("IG_BRIDGE_IMAGE_BUILD") != "1" {
		return
	}
	if _, err := os.Stat(fixtureDir); err != nil {
		t.Skipf("image build: %s is outside the build context", fixtureDir)
	}
}

// contractFixture is the on-disk shape. `route`, `path` and `request` (a
// write route's JSON body, absent on a read) document what was asked;
// `status` and `body` are what the bridge answered.
type contractFixture struct {
	Route   string          `json:"route"`
	Path    string          `json:"path"`
	Request json.RawMessage `json:"request,omitempty"`
	Status  int             `json:"status"`
	Body    json.RawMessage `json:"body"`
}

const (
	synthIGID     = "10000001"
	synthFBID     = 100000000000001
	synthUsername = "example_friend"
)

func synthProfileUser() *slidetypes.User {
	return &slidetypes.User{
		InteropMessagingUserFBID: synthFBID,
		ID:                       synthIGID,
		Username:                 synthUsername,
		FullName:                 "Example Friend",
		LatestReelMedia:          1700000000,
		FriendshipStatus: struct {
			IsRestricted bool  `json:"is_restricted"`
			Blocking     *bool `json:"blocking"`
			Following    bool  `json:"following"`
		}{Following: true},
	}
}

// synthSocialEnvelope is a `PolarisProfilePageContentQuery` answer in the
// shape `parseSocialProfile` reads.
const synthSocialEnvelope = `{"data":{"user":{
	"is_private": true,
	"biography": "Synthetic bio for contract tests.",
	"external_url": "https://example.invalid/",
	"follower_count": 120,
	"following_count": 80,
	"mutual_followers_count": 3,
	"media_count": 42,
	"total_clips_count": 2,
	"is_business": false,
	"is_professional_account": null,
	"category": null,
	"profile_pic_url": "https://scontent.cdninstagram.com/v/t51/synthetic-pic.jpg",
	"friendship_status": {"followed_by": true}
}}}`

// synthGraphQLErrors is the 200-with-`errors` shape the social half refuses.
const synthGraphQLErrors = `{"errors":[{"message":"synthetic field exception","code":1675030,"summary":"Query error"}],"data":null}`

// synthSearchResults is GET /accounts?query='s hit list, in the synthetic
// placeholder ranges the rest of this file uses. No is_private: the search
// this route calls does not carry that field (domain.AccountSummary's doc
// comment says why), so there is nothing to fake for it.
func synthSearchResults() []*slidetypes.SearchResult {
	return []*slidetypes.SearchResult{
		{PK: synthIGID, Username: synthUsername, FullName: "Example Friend", InteropMessagingUserFBID: synthFBID},
		{PK: "10000002", Username: "example_second_result", IsVerified: true},
	}
}

// synthUsernameLookupResults is GET /accounts?username='s raw hits BEFORE the
// exact-match filter (app.LookupAccountByUsername): a fuzzy hit ranks ahead
// of the exact one, the the search probe (docs/design/platform/instagram.md) shape (: "one exact match was not the first
// result"). A route that ever took items[0] would answer the wrong account
// against this fixture.
func synthUsernameLookupResults() []*slidetypes.SearchResult {
	return []*slidetypes.SearchResult{
		{PK: "10000010", Username: "example_friendlier", FullName: "Not The One"},
		{PK: synthIGID, Username: synthUsername, FullName: "Example Friend", InteropMessagingUserFBID: synthFBID},
	}
}

// synthUsernameLookupAmbiguous is two hits that both match synthUsername
// case-insensitively — data Instagram would never really produce (usernames
// are unique), which is exactly what makes it the ErrUpstreamRejected case.
func synthUsernameLookupAmbiguous() []*slidetypes.SearchResult {
	return []*slidetypes.SearchResult{
		{PK: synthIGID, Username: synthUsername},
		{PK: "10000099", Username: strings.ToUpper(synthUsername)},
	}
}

// synthPK is the n-th synthetic story frame pk, a 9 then n zero-padded to 17
// digits: the values the Python client's tests assert against
// (tests/unit/test_instagram_views.py). Built rather than written so this
// source carries no id-shaped literal, while story_found.json keeps the bytes
// it had when the read was REST.
func synthPK(n int) string { return fmt.Sprintf("9%017d", n) }

// synthStoryJSON is a `PolarisStoriesV3ReelPageStandaloneQuery` answer in the
// S0 shape (docs/design/cognition/loop.md): the reel's own
// `expiring_at` null, each frame's its own.
func synthStoryJSON() string {
	return `{"data":{"xdt_api__v1__feed__reels_media":{"reels_media":[{
  "id": "` + synthIGID + `", "reel_type": "user_reel", "seen": 0, "expiring_at": null,
  "user": {"pk": "` + synthIGID + `", "username": "` + synthUsername + `"},
  "items": [
    {"pk": "` + synthPK(1) + `", "taken_at": 1700000000, "expiring_at": 1700086400, "media_type": 1,
     ` + synthStoryWords + `
     "image_versions2": {"candidates": [{"width": 1080, "height": 1920, "url": "https://scontent.cdninstagram.com/v/t51/synthetic-1.jpg?oh=00_A&oe=0"}]}},
    {"pk": "` + synthPK(2) + `", "taken_at": 1700003600, "expiring_at": 1700086400, "media_type": 2, "caption": null, "usertags": {"in": []},
     "image_versions2": {"candidates": [{"width": 1080, "height": 1920, "url": "https://scontent.cdninstagram.com/v/t51/synthetic-2-cover.jpg?oh=00_B&oe=0"}]},
     "video_versions": [{"width": 1080, "url": "https://instagram.fxxx1-1.fbcdn.net/v/t50/synthetic-2.mp4?oh=00_C&oe=0"}]},
    ` + synthStoryNoPK + `
  ]}]}}}`
}

// The author's words and Instagram's description of the frame. The bridge
// forwards both; the Python client must not (a story result is a reference,
// never content), and these are the values it asserts against.
const synthStoryWords = `"caption": {"text": "synthetic caption text"}, "accessibility_caption": "synthetic alt text",
     "story_locations": [{"location": {"pk": "3001", "name": "Placeholder Harbour"}}],
     "usertags": {"in": [{"user": {"username": "synth.tagged"}}]},
     "reel_mentions": [{"user": {"username": "synth_mentioned"}}],`

// A frame with NO `pk`. `storyFrame` then falls back to `id`, which Instagram
// shapes as `<pk>_<owner igid>`, so the frame's `id` carries the story
// OWNER's igid. The Python client must never hand that to the model
// (docs/design/platform/instagram.md, R-18); this row is what it is tested against.
var synthStoryNoPK = `{"id": "` + synthPK(3) + `_` + synthIGID + `", "taken_at": 1700007200, "expiring_at": 1700086400, "media_type": 1,
     "image_versions2": {"candidates": [{"width": 1080, "height": 1920, "url": "https://scontent.cdninstagram.com/v/t51/synthetic-3.jpg?oh=00_D&oe=0"}]}}`

// synthStaleQuery is a GraphQL error naming the document: a rotated doc_id.
// UNMEASURED wording (docs.go's staleMarkers).
const synthStaleQuery = `{"errors":[{"message":"PersistedQueryNotFound","code":1675002,"summary":"Query not found"}]}`

// synthTimelineJSON is one `PolarisProfilePostsTabContentQuery_connection`
// page for the synthetic account: a reel and a carousel post, more after it
// when `more` is set. The reel carries every count; the carousel's author hid
// its likes, and it carries no `media_repost_count`.
func synthTimelineJSON(more bool) string {
	pageInfo := `{"end_cursor": null, "has_next_page": false}`
	if more {
		pageInfo = `{"end_cursor": "synthetic-cursor-1", "has_next_page": true}`
	}
	return `{"data":{"xdt_api__v1__feed__user_timeline_graphql_connection":{"edges":[
  {"node": {"code": "SynthReel01", "pk": "2001", "id": "2001_` + synthIGID + `", "user": {"pk": "` + synthIGID + `"}, "taken_at": 1700000300,
    "caption": {"text": "synthetic reel caption"}, "media_type": 2, "product_type": "clips", "usertags": {"in": []},
    "like_count": 31, "comment_count": 4, "media_repost_count": 2, "like_and_view_counts_disabled": false,
    "video_duration": 7.5, "video_versions": [{"width": 720, "height": 1280, "url": "https://instagram.fxxx1-1.fbcdn.net/v/t50/synthetic-r.mp4"}],
    "image_versions2": {"candidates": [{"width": 720, "height": 1280, "url": "https://scontent.cdninstagram.com/v/t51/synthetic-r.jpg"}]}}},
  {"node": {"code": "SynthPost02", "pk": "2002", "id": "2002_` + synthIGID + `", "user": {"pk": "` + synthIGID + `"}, "taken_at": 1700000200,
    "caption": null, "media_type": 8, "product_type": "carousel_container", "carousel_media_count": 3,
    "like_count": 12, "comment_count": 0, "like_and_view_counts_disabled": true,
    "accessibility_caption": "a photo of a plate",
    "location": {"pk": "3002", "name": "Placeholder Square", "lat": 0.0, "lng": 0.0},
    "carousel_media": [
      {"media_type": 1, "usertags": {"in": [{"user": {"username": "synth.tagged"}}]}, "image_versions2": {"candidates": [{"width": 1080, "height": 1080, "url": "https://scontent.cdninstagram.com/v/t51/synthetic-c1.jpg"}]}},
      {"media_type": 2, "usertags": {"in": [{"user": {"username": "Synth.Tagged"}}, {"user": {"username": "synth_other"}}]},
       "image_versions2": {"candidates": [{"width": 1080, "height": 1080, "url": "https://scontent.cdninstagram.com/v/t51/synthetic-c2.jpg"}]},
       "video_versions": [{"width": 1080, "height": 1080, "url": "https://instagram.fxxx1-1.fbcdn.net/v/t50/synthetic-c2.mp4"}]}]}}
], "page_info": ` + pageInfo + `}}}`
}

// contractCase is one fixture: how to set the bridge up, and what to ask.
// `method` defaults to GET; `request` is a write route's JSON body.
type contractCase struct {
	file    string
	route   string
	path    string
	method  string
	request any
	fake    func() *fakeIG
	social  func() gateway.GraphQLIssuer // nil: the default issuer resolution
	opts    []bridgeOpt                  // optional session adjustments
	// rest is what Instagram's web API answers; set, the case asks the write bearer's surface.
	rest func() *fakeig.REST
}

func contractCases() []contractCase {
	return append(readContractCases(), socialContractCases()...)
}

// socialContractCases are the write bearer's routes, which the social write bridge calls.
func socialContractCases() []contractCase {
	const act, state = "POST /social/actions", "GET /social/state"
	target := "post:" + fakeig.CarouselShortcode
	request := func(operation string) map[string]any {
		return map[string]any{"account": "primary", "operation": operation, "canonical_target_id": target}
	}
	answering := func(a fakeig.RESTAnswer) []bridgeOpt { return []bridgeOpt{withLikes(likesAnswering(a))} }
	stateAnswering := func(a fakeig.RESTAnswer) func() *fakeig.REST {
		return func() *fakeig.REST {
			rest := likedREST()
			rest.Answer("GET "+mediaInfoURL, a)
			return rest
		}
	}
	taken := []bridgeOpt{withLikes(&fakeig.Likes{})}
	story := request("media_like")
	story["canonical_target_id"] = storyTarget
	ended := []bridgeOpt{withLikes(showing(fakeig.RESTAnswer{Body: fakeig.NoStoryJSON}))}
	checkpoint := fakeig.RESTAnswer{Status: http.StatusBadRequest, Body: `{"message":"checkpoint_required"}`}
	// The follow and the comment of her own, and the state a follow leaves.
	commented := request("media_comment")
	commented["text"] = "synthetic comment"
	followed := request("user_follow")
	followed["canonical_target_id"] = accountTarget
	own := []bridgeOpt{withOwnActs(&fakeig.Likes{})}
	following := []bridgeOpt{withIssuer(&profileAnswering{answer: fakeig.RESTAnswer{
		Body: profileOf("4001", `{"following":true,"outgoing_request":false}`)}})}
	cases := []contractCase{
		{file: "social_follow_ok.json", request: followed, opts: own},
		{file: "social_comment_ok.json", request: commented, opts: own},
		{file: "social_state_following.json", path: "/social/state?account=primary&canonical_target_id=" + accountTarget, opts: following},
		{file: "social_like_ok.json", request: request("media_like"), opts: taken},
		{file: "social_unlike_ok.json", request: request("media_unlike"), opts: taken},
		{file: "social_save_unsupported_501.json", request: request("media_save"), opts: taken},
		{file: "social_like_checkpoint_409.json", request: request("media_like"), opts: answering(checkpoint)},
		{file: "social_like_rate_limited_429.json", request: request("media_like"), opts: answering(fakeig.RESTAnswer{Status: 429})},
		{file: "social_like_blocked_403.json", request: request("media_like"), opts: answering(fakeig.RESTAnswer{Status: 400, Body: `{"message":"feedback_required"}`})},
		{file: "social_like_refused_422.json", request: request("media_like"), opts: answering(fakeig.RESTAnswer{Status: 400, Body: `{}`})},
		{file: "social_like_uncertain_502.json", request: request("media_like"), opts: answering(fakeig.RESTAnswer{Status: 500, Body: `{}`})},
		{file: "social_like_rebuilding_503.json", request: request("media_like"), opts: []bridgeOpt{withLikes(&fakeig.Likes{}), withNoClient()}},
		{file: "social_story_gone_404.json", request: story, opts: ended},
		{file: "social_state_liked.json", rest: likedREST},
		{file: "social_state_not_liked.json", rest: stateAnswering(fakeig.RESTAnswer{Body: likedJSON(fakeig.CarouselMediaID, "false")})},
		{file: "social_state_checkpoint_409.json", rest: stateAnswering(checkpoint)},
	}
	for i := range cases {
		c := &cases[i]
		c.fake = func() *fakeIG { return &fakeIG{} }
		if c.request != nil {
			c.route, c.path, c.method = act, "/social/actions", http.MethodPost
		} else {
			c.route, c.path = state, cmp.Or(c.path, "/social/state?account=primary&canonical_target_id="+target)
		}
	}
	return cases
}

func readContractCases() []contractCase {
	return []contractCase{
		{
			file: "account_ok.json", route: "GET /accounts/{igid}", path: "/accounts/" + synthIGID,
			fake:   func() *fakeIG { return &fakeIG{ProfileUserSet: true, ProfileUser: synthProfileUser()} },
			social: func() gateway.GraphQLIssuer { return &fakeGraphQLIssuer{body: []byte(synthSocialEnvelope)} },
		},
		{
			// GetProfile answered; the second, social call did not. The read
			// still succeeds, and `social_available: false` says what is
			// missing — an empty bio here is NOT "this account has no bio".
			file: "account_social_unavailable.json", route: "GET /accounts/{igid}", path: "/accounts/" + synthIGID,
			fake:   func() *fakeIG { return &fakeIG{ProfileUserSet: true, ProfileUser: synthProfileUser()} },
			social: func() gateway.GraphQLIssuer { return &fakeGraphQLIssuer{body: []byte(synthGraphQLErrors)} },
		},
		{
			// 200 with no user: the igid names no account (`errNoProfile`).
			file: "account_not_found_404.json", route: "GET /accounts/{igid}", path: "/accounts/" + synthIGID,
			fake: func() *fakeIG { return &fakeIG{ProfileUserSet: true, ProfileUser: nil} },
		},
		{
			// The session needs a human; retrying hammers a challenged account.
			file: "account_checkpointed_409.json", route: "GET /accounts/{igid}", path: "/accounts/" + synthIGID,
			fake: func() *fakeIG { return &fakeIG{ProfileErr: httpclient.ErrCheckpointRequired} },
		},
		{
			// Between sessions: no client to read with.
			file: "account_reconnecting_503.json", route: "GET /accounts/{igid}", path: "/accounts/" + synthIGID,
			fake: func() *fakeIG { return &fakeIG{} },
			opts: []bridgeOpt{withNoClient()},
		},
		{
			file: "story_found.json", route: "GET /accounts/{igid}/story", path: "/accounts/" + synthIGID + "/story",
			fake: func() *fakeIG { return &fakeIG{StoryBody: []byte(synthStoryJSON())} },
		},
		{
			// An empty reels_media: no story up, OR not permitted to see it.
			// The route has no "no such account" answer; this is it too.
			file: "story_not_found.json", route: "GET /accounts/{igid}/story", path: "/accounts/" + synthIGID + "/story",
			fake: func() *fakeIG { return &fakeIG{StoryBody: []byte(fakeig.NoStoryJSON)} },
		},
		{
			file: "story_checkpointed_409.json", route: "GET /accounts/{igid}/story", path: "/accounts/" + synthIGID + "/story",
			fake: func() *fakeIG { return &fakeIG{DocErr: httpclient.ErrCheckpointRequired} },
		},
		{
			// A rotated doc_id: halt this read, not the login (docs/design/cognition/loop.md).
			file: "story_stale_query_501.json", route: "GET /accounts/{igid}/story", path: "/accounts/" + synthIGID + "/story",
			fake: func() *fakeIG { return &fakeIG{StoryBody: []byte(synthStaleQuery)} },
		},
		{
			file: "story_unconfigured_501.json", route: "GET /accounts/{igid}/story", path: "/accounts/" + synthIGID + "/story",
			fake: func() *fakeIG { return &fakeIG{} },
			opts: []bridgeOpt{withDocs(gateway.QueryDocs{Timeline: testTimelineDocID})},
		},
		// GET /accounts/{igid}/items (docs/design/cognition/loop.md): one timeline page.
		{
			file: "items_ok.json", route: "GET /accounts/{igid}/items", path: "/accounts/" + synthIGID + "/items",
			fake: func() *fakeIG {
				return &fakeIG{ProfileUserSet: true, ProfileUser: synthProfileUser(), TimelineBody: []byte(synthTimelineJSON(true))}
			},
		},
		{
			// The end of the timeline: `next_cursor: null`.
			file: "items_last_page.json", route: "GET /accounts/{igid}/items", path: "/accounts/" + synthIGID + "/items?after=synthetic-cursor-1",
			fake: func() *fakeIG {
				return &fakeIG{ProfileUserSet: true, ProfileUser: synthProfileUser(), TimelineBody: []byte(synthTimelineJSON(false))}
			},
		},
		{
			file: "items_stale_query_501.json", route: "GET /accounts/{igid}/items", path: "/accounts/" + synthIGID + "/items",
			fake: func() *fakeIG {
				return &fakeIG{ProfileUserSet: true, ProfileUser: synthProfileUser(), TimelineBody: []byte(synthStaleQuery)}
			},
		},
		{
			file: "items_unconfigured_501.json", route: "GET /accounts/{igid}/items", path: "/accounts/" + synthIGID + "/items",
			fake: func() *fakeIG { return &fakeIG{ProfileUserSet: true, ProfileUser: synthProfileUser()} },
			opts: []bridgeOpt{withDocs(gateway.QueryDocs{Story: testStoryDocID})},
		},
		{
			file: "items_checkpointed_409.json", route: "GET /accounts/{igid}/items", path: "/accounts/" + synthIGID + "/items",
			fake: func() *fakeIG { return &fakeIG{ProfileErr: httpclient.ErrCheckpointRequired} },
		},
		{
			// The first fixture on the NEW response conventions (docs/design/platform/instagram.md «Messaging contract»:):
			// {"items":[...],"next_cursor":null}, no "ok" field.
			file: "accounts_search_ok.json", route: "GET /accounts", path: "/accounts?query=example",
			fake: func() *fakeIG {
				return &fakeIG{SearchResultsSet: true, SearchResults: synthSearchResults()}
			},
		},
		{
			// A search that matched nobody is a normal 200 with an empty list,
			// not an error.
			file: "accounts_search_empty.json", route: "GET /accounts", path: "/accounts?query=nobody-matches-this",
			fake: func() *fakeIG { return &fakeIG{SearchResultsSet: true, SearchResults: nil} },
		},
		{
			// The new envelope's failure shape: {"error":{"code","message"}}.
			file: "accounts_search_bad_query_400.json", route: "GET /accounts", path: "/accounts?query=",
			fake: func() *fakeIG { return &fakeIG{} },
		},
		{
			// The exact-match rule (app.LookupAccountByUsername, /design/instagram-adoption/social.md):
			// a fuzzy hit ranks first, and this route must still answer the
			// exact one rather than items[0] — the the search probe (docs/design/platform/instagram.md) case where "one exact
			// match was not the first result".
			file: "accounts_by_username_found.json", route: "GET /accounts", path: "/accounts?username=" + synthUsername,
			fake: func() *fakeIG {
				return &fakeIG{SearchResultsSet: true, SearchResults: synthUsernameLookupResults()}
			},
		},
		{
			// No hit equals the input exactly: an empty list, the same
			// "search found nobody" convention ?query= already uses.
			file: "accounts_by_username_not_found.json", route: "GET /accounts", path: "/accounts?username=nonexistent_handle",
			fake: func() *fakeIG {
				return &fakeIG{SearchResultsSet: true, SearchResults: synthUsernameLookupResults()}
			},
		},
		{
			// Malformed input never reaches the use case: 400 before the
			// session gate, and domain.ParseUsername's own text (which
			// embeds the raw input) never reaches this envelope.
			file: "accounts_by_username_bad_username_400.json", route: "GET /accounts", path: "/accounts?username=bad-username",
			fake: func() *fakeIG { return &fakeIG{} },
		},
		{
			// Two exact, case-insensitive matches for one username cannot
			// happen for real data (usernames are unique): 502
			// upstream_rejected, never a silent items[0] pick.
			file: "accounts_by_username_ambiguous_502.json", route: "GET /accounts", path: "/accounts?username=" + synthUsername,
			fake: func() *fakeIG {
				return &fakeIG{SearchResultsSet: true, SearchResults: synthUsernameLookupAmbiguous()}
			},
		},
		// GET /posts/{shortcode} (), on the new conventions. The
		// upstream bytes behind these are UNMEASURED and synthetic
		// (fakeig/posts.go): a carousel of three, mixed, in order.
		{
			file: "posts_carousel_ok.json", route: "GET /posts/{shortcode}", path: "/posts/" + fakeig.CarouselShortcode,
			fake: func() *fakeIG { return &fakeIG{} },
		},
		{
			// A shortcode outside base64url: refused at the edge.
			file: "posts_bad_shortcode_400.json", route: "GET /posts/{shortcode}", path: "/posts/not.a.shortcode",
			fake: func() *fakeIG { return &fakeIG{} },
		},
		{
			// Instagram answered 404 for the decoded id.
			file: "posts_not_found_404.json", route: "GET /posts/{shortcode}", path: "/posts/C3L9IQOygAE",
			fake: func() *fakeIG { return &fakeIG{} },
		},
		{
			// Any other refusal, including a failure inside an HTTP 200. A
			// deleted post and a private one Nora does not follow are
			// expected to land here or at 404; which, is the live probe's.
			file: "posts_upstream_rejected_502.json", route: "GET /posts/{shortcode}", path: "/posts/" + fakeig.CarouselShortcode,
			fake: func() *fakeIG {
				return &fakeIG{MediaErr: fakeig.LibraryStatusError(fakeig.CarouselMediaID, 400)}
			},
		},
		{
			// Longer than 11 characters: well formed, no decoding known.
			file: "posts_long_shortcode_501.json", route: "GET /posts/{shortcode}", path: "/posts/" + fakeig.CarouselShortcode + "xyz",
			fake: func() *fakeIG { return &fakeIG{} },
		},
		// Account search reports these bridge failures as unavailable.
		{
			file: "accounts_search_checkpointed_409.json", route: "GET /accounts", path: "/accounts?query=example",
			fake: func() *fakeIG { return &fakeIG{SearchErr: httpclient.ErrCheckpointRequired} },
		},
		{
			file: "accounts_search_upstream_rejected_502.json", route: "GET /accounts", path: "/accounts?query=example",
			fake: func() *fakeIG {
				return &fakeIG{SearchErr: (&types.ErrorResponse{Errors: []*types.GraphQLError{
					{Message: "synthetic field exception", Summary: "Query error", Code: 1675030},
				}}).AsError()}
			},
		},
		{
			file: "accounts_search_reconnecting_503.json", route: "GET /accounts", path: "/accounts?query=example",
			fake: func() *fakeIG { return &fakeIG{} },
			opts: []bridgeOpt{withNoClient()},
		},
	}
}

func runContractCase(t *testing.T, tc contractCase) contractFixture {
	t.Helper()
	opts := append([]bridgeOpt{}, tc.opts...)
	if tc.social != nil {
		opts = append(opts, withIssuer(tc.social()))
	}
	if tc.rest != nil {
		opts = append(opts, withREST(tc.rest()))
	}
	f := tc.fake()
	b := newTestBridge(t, f, opts...)
	method := tc.method
	if method == "" {
		method = http.MethodGet
	}
	var reqBody json.RawMessage
	if tc.request != nil {
		blob, err := json.Marshal(tc.request)
		if err != nil {
			t.Fatal(err)
		}
		reqBody = blob
	}
	req := httptest.NewRequest(method, tc.path, bytes.NewReader(reqBody))
	rec := httptest.NewRecorder()
	surface := b.routes()
	if strings.HasPrefix(tc.path, "/social/") {
		surface = b.social
	}
	surface.ServeHTTP(rec, req)
	return contractFixture{
		Route: tc.route, Path: tc.path, Request: reqBody, Status: rec.Code,
		Body: json.RawMessage(bytes.TrimSpace(rec.Body.Bytes())),
	}
}

// TestContractFixtures regenerates (with -update) or checks every shared
// fixture against what the handlers answer today.
func TestContractFixtures(t *testing.T) {
	skipOutsideTheRepo(t)
	for _, tc := range contractCases() {
		t.Run(tc.file, func(t *testing.T) {
			got := runContractCase(t, tc)
			path := filepath.Join(fixtureDir, tc.file)
			if *updateFixtures {
				blob, err := json.MarshalIndent(got, "", "  ")
				if err != nil {
					t.Fatal(err)
				}
				if err := os.MkdirAll(fixtureDir, 0o755); err != nil {
					t.Fatal(err)
				}
				if err := os.WriteFile(path, append(blob, '\n'), 0o644); err != nil {
					t.Fatal(err)
				}
				return
			}
			raw, err := os.ReadFile(path)
			if err != nil {
				t.Fatalf("missing fixture %s (run with -update): %v", path, err)
			}
			var want contractFixture
			if err := json.Unmarshal(raw, &want); err != nil {
				t.Fatalf("fixture %s does not decode: %v", path, err)
			}
			if got.Route != want.Route || got.Path != want.Path || got.Status != want.Status {
				t.Fatalf("%s: route/path/status = %s %s %d, fixture has %s %s %d",
					tc.file, got.Route, got.Path, got.Status, want.Route, want.Path, want.Status)
			}
			if !jsonEqual(t, got.Request, want.Request) {
				t.Errorf("%s: the request no longer matches the fixture's: got %s, want %s",
					tc.file, got.Request, want.Request)
			}
			// Compared as decoded JSON, not bytes: indentation is the
			// fixture's, key order and spacing are the encoder's.
			var gotBody, wantBody any
			if err := json.Unmarshal(got.Body, &gotBody); err != nil {
				t.Fatalf("handler body is not JSON: %v (%s)", err, got.Body)
			}
			if err := json.Unmarshal(want.Body, &wantBody); err != nil {
				t.Fatalf("fixture body is not JSON: %v", err)
			}
			if !reflect.DeepEqual(gotBody, wantBody) {
				t.Errorf("%s: the handler's body no longer matches the shared fixture — "+
					"Nora's client is tested against the fixture, so this is a contract "+
					"change on both sides.\n got: %s\nwant: %s", tc.file, got.Body, want.Body)
			}
		})
	}
}

// jsonEqual compares two JSON values decoded, treating absent as absent.
func jsonEqual(t *testing.T, a, b json.RawMessage) bool {
	t.Helper()
	if len(a) == 0 || len(b) == 0 {
		return len(a) == len(b)
	}
	var av, bv any
	if err := json.Unmarshal(a, &av); err != nil {
		t.Fatalf("not JSON: %s", a)
	}
	if err := json.Unmarshal(b, &bv); err != nil {
		t.Fatalf("not JSON: %s", b)
	}
	return reflect.DeepEqual(av, bv)
}

// No fixture body carries the `ok` field (bridge.md): success is the resource and
// the status says it succeeded; failure is the envelope. A body that kept
// `ok` would be a shape Nora's side no longer reads, still pinned as if it did.
func TestNoContractFixtureCarriesOk(t *testing.T) {
	for _, tc := range contractCases() {
		got := runContractCase(t, tc)
		var body map[string]any
		if err := json.Unmarshal(got.Body, &body); err != nil {
			t.Fatalf("%s: body is not a JSON object: %s", tc.file, got.Body)
		}
		// The social write bridge's own contract asks for `ok` on a write that succeeded.
		if _, has := body["ok"]; has && tc.route != "POST /social/actions" {
			t.Errorf("%s: the body carries `ok`: %s", tc.file, got.Body)
		}
		if got.Status != http.StatusOK {
			env, _ := body["error"].(map[string]any)
			if len(body) != 1 || env["code"] == nil || env["message"] == nil {
				t.Errorf("%s: a %d is not the error envelope: %s", tc.file, got.Status, got.Body)
			}
		}
	}
}

// TestContractFixturesHaveNoOrphans: every committed fixture is produced by a
// case above. A fixture nothing regenerates is a shape the bridge is no longer
// held to while the Python tests still read it.
func TestContractFixturesHaveNoOrphans(t *testing.T) {
	skipOutsideTheRepo(t)
	entries, err := os.ReadDir(fixtureDir)
	if err != nil {
		t.Fatalf("cannot read %s: %v", fixtureDir, err)
	}
	made := map[string]bool{}
	for _, tc := range contractCases() {
		made[tc.file] = true
	}
	var orphans []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".json") && !made[e.Name()] {
			orphans = append(orphans, e.Name())
		}
	}
	sort.Strings(orphans)
	if len(orphans) > 0 {
		t.Errorf("fixtures no case generates: %v", orphans)
	}
}

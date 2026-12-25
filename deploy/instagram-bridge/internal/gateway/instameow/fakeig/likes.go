package fakeig

import (
	"context"
	"fmt"
	"net/http"
	"sync"

	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
)

// The web client's documents for an act, and a clean answer to each, as its own code declares them.
const (
	LikeDocument   = "usePolarisLikeMediaXIGLikeMutation"
	UnlikeDocument = "usePolarisLikeMediaXIGUnlikeMutation"

	LikedJSON   = `{"data":{"xig_media_like":{"media":{"id":"1","has_liked":true}}},"extensions":{"is_final":true}}`
	UnlikedJSON = `{"data":{"xig_media_unlike":{"media":{"id":"1","has_liked":false}}},"extensions":{"is_final":true}}`

	StoryLikeDocument   = "usePolarisStoriesV4LikeMutationLikeMutation"
	StoryUnlikeDocument = "usePolarisStoriesV4LikeMutationUnlikeMutation"

	StoryLikedJSON   = `{"data":{"xig_send_story_like":{"status":true}},"extensions":{"is_final":true}}`
	StoryUnlikedJSON = `{"data":{"xig_unsend_story_like":{"status":true}},"extensions":{"is_final":true}}`

	FollowDocument  = "usePolarisFollowMutation"
	CommentDocument = "PolarisPostCommentInputRevampedMutation"

	FollowedJSON = `{"data":{"xdt_create_friendship":{"username":"synth.account","friendship_status":` +
		`{"following":true,"outgoing_request":false}}},"extensions":{"is_final":true}}`
	CommentedJSON = `{"data":{"xig_comment_create":{"__typename":"XIGCommentCreateMutationSuccessResponse",` +
		`"comment":{"created_at":1790000000,"pk":"7001","text":"synthetic comment","user":{"pk":"18247361241432477"}}}},` +
		`"extensions":{"is_final":true}}`
)

// Likes is a gateway's DocIssuer that takes every act, shows MeasuredStoryJSON and records
// every request. Any other document is answered 400, as IG answers one it does not know.
type Likes struct {
	mu     sync.Mutex
	answer *RESTAnswer
	story  *RESTAnswer
	calls  []DocRequest
}

// Story replaces the story that is shown.
func (f *Likes) Story(a RESTAnswer) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.story = &a
}

// Answer replaces the clean answer to every act.
func (f *Likes) Answer(a RESTAnswer) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.answer = &a
}

// Calls is every request so far.
func (f *Likes) Calls() []DocRequest {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]DocRequest(nil), f.calls...)
}

func (f *Likes) MakeDocRequest(
	_ context.Context, endpoint, referer, friendlyName, docID string, variables []byte,
) (*http.Response, []byte, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = append(f.calls, DocRequest{
		Endpoint: endpoint, Referer: referer, FriendlyName: friendlyName,
		DocID: docID, Variables: string(variables),
	})
	clean, known := map[string]string{
		LikeDocument: LikedJSON, UnlikeDocument: UnlikedJSON,
		StoryLikeDocument: StoryLikedJSON, StoryUnlikeDocument: StoryUnlikedJSON,
		StoryDocument: MeasuredStoryJSON, FollowDocument: FollowedJSON, CommentDocument: CommentedJSON,
	}[friendlyName]
	a := RESTAnswer{Body: clean}
	switch {
	case friendlyName == StoryDocument:
		if f.story != nil {
			a = *f.story
		}
	case !known:
		a = RESTAnswer{Status: http.StatusBadRequest, Body: `{"errors":[{"message":"unknown document","code":1}]}`}
	case f.answer != nil:
		a = *f.answer
	}
	if a.Err != nil {
		return nil, nil, a.Err
	}
	if a.Status == 0 {
		a.Status = http.StatusOK
	}
	if a.Status >= 400 {
		// The live library answers these with an error and the response and body.
		return &http.Response{StatusCode: a.Status}, []byte(a.Body),
			fmt.Errorf("%w %d", httpclient.ErrUnexpectedError, a.Status)
	}
	return &http.Response{StatusCode: a.Status}, []byte(a.Body), nil
}

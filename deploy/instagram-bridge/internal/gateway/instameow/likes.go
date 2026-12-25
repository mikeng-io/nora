package instameow

// This account's own like on one post or story frame. The writes are the web client's own GraphQL
// documents, sent as its reads are (docs.go), because the older REST address answers 404. Whether a
// post is liked is a REST read; whether a frame is, its owner's story says (story_likes.go).

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"time"

	"instagram-bridge/internal/domain"

	"go.opentelemetry.io/otel/attribute"
)

const (
	mediaInfoEndpoint = "https://www.instagram.com/api/v1/media/%s/info/"

	// likeTimeout is below the write bridge's own 15 s, so that bridge hears what happened.
	likeTimeout = 10 * time.Second
)

func likeDoc(docID string) webDoc {
	return webDoc{
		friendlyName: "usePolarisLikeMediaXIGLikeMutation", endpoint: graphqlAPIEndpoint,
		docID: docID, env: EnvLikeDocID, label: "media_like", root: "xig_media_like",
	}
}

func unlikeDoc(docID string) webDoc {
	return webDoc{
		friendlyName: "usePolarisLikeMediaXIGUnlikeMutation", endpoint: graphqlAPIEndpoint,
		docID: docID, env: EnvUnlikeDocID, label: "media_unlike", root: "xig_media_unlike",
	}
}

// likeInput is what the web client sends from a post's own page. It adds the last two to every
// mutation by itself.
type likeInput struct {
	ContainerModule  string `json:"container_module,omitempty"`
	MediaID          string `json:"media_id"`
	ActorID          string `json:"actor_id"`
	ClientMutationID string `json:"client_mutation_id"`
}

// setLiked sends one like or unlike, once, as the account `actor`. It has its own sender because
// graphqlDoc refuses a mutation, so that no read can become one. ErrNotPosted means that Instagram
// refused; any other failure may have taken effect.
func setLiked(ctx context.Context, issuer DocIssuer, d webDoc, media domain.MediaID, actor, page string) error {
	input := likeInput{MediaID: media.String(), ActorID: actor, ClientMutationID: "1"}
	variables := map[string]any{}
	switch d.env {
	case EnvLikeDocID:
		input.ContainerModule = "single_post"
		fallthrough
	case EnvUnlikeDocID:
		variables["include_hidden_likes_string_variant"] = false
	}
	variables["input"] = input
	payload, err := json.Marshal(variables)
	if err != nil {
		return err
	}
	ctx, span := startUpstream(ctx, "instagram.graphql "+d.friendlyName,
		attribute.String("instagram.graphql.document", d.friendlyName))
	defer span.End()
	resp, raw, err := issuer.MakeDocRequest(ctx, d.endpoint, page, d.friendlyName, d.docID, payload)
	status := 0
	if resp != nil {
		status = resp.StatusCode
	}
	reason := docBlockReason(status, raw)
	is := takenIn(raw, d)
	if status == http.StatusOK && is != nil && *is {
		return nil // whatever else the answer complains of
	}
	if err == nil && status >= 300 && status < 400 {
		err = redirectError(d.label, resp)
		failSpan(span, errorType(err), err)
	} else if _, _, err = graphqlAnswer(span, d.label, resp, raw, err, &d); err == nil {
		err = domain.Classify(domain.ErrUpstreamRejected, errors.New("the answer does not say so"))
	}
	// Fixed text: what Instagram or the transport says may name the post.
	failed := &fixedTextError{msg: fmt.Sprintf("%s failed (HTTP %d)", d.label, status), cause: err}
	_, stale := d.staleIn(raw)
	switch {
	case errors.Is(err, domain.ErrNeedsHuman):
		if sentinel := humanSentinel(err); sentinel != nil {
			failed.msg = d.label + ": " + sentinel.Error()
		}
		return failed
	case reason != "":
		return &domain.ActionBlocked{Reason: reason, Err: failed}
	case status >= 400 && status < 500 && !errors.Is(err, domain.ErrStaleQuery):
		// Also a 404, which is about the address or the document and says nothing of the post.
		return domain.Classify(domain.ErrNotPosted, failed)
	case errors.Is(err, domain.ErrStaleQuery) && (!stale || is != nil):
		// Without the expected result and without a word about the document, or with a word about
		// the post, a 200 does not prove that nothing was done.
		return domain.Classify(domain.ErrUpstreamRejected, &fixedTextError{msg: failed.msg})
	case errors.Is(err, domain.ErrStaleQuery):
		failed.msg = d.label + ": Instagram does not know the document; capture " + d.env + " again"
	}
	return failed
}

// docBlockReason is blockReason for a document: a GraphQL error names the block deeper in the answer.
func docBlockReason(status int, raw []byte) string {
	reason := blockReason(status, raw)
	if reason == "" && bytes.Contains(raw, []byte("feedback_required")) {
		reason = domain.BlockFeedbackRequired
	}
	return reason
}

// takenIn is the answer's own word on whether the act was taken, or nil: a post's `has_liked`, a
// story's `status`, as the web client reads each. Without it no answer is a success.
func takenIn(raw []byte, d webDoc) *bool {
	var answer struct {
		Data map[string]json.RawMessage `json:"data"`
	}
	var result struct {
		Status any `json:"status"`
		Media  struct {
			HasLiked *bool `json:"has_liked"`
		} `json:"media"`
	}
	if json.Unmarshal(raw, &answer) != nil || json.Unmarshal(answer.Data[d.root], &result) != nil {
		return nil
	}
	switch d.env {
	case EnvStoryLikeDocID, EnvStoryUnlikeDocID:
		if taken, said := result.Status.(bool); said {
			return &taken
		}
	case EnvLikeDocID, EnvUnlikeDocID:
		if liked := result.Media.HasLiked; liked != nil {
			taken := *liked == (d.env == EnvLikeDocID)
			return &taken
		}
	}
	return nil
}

// readLiked reads `has_liked` off the post. An answer about another post, or one without the
// field, is a failed read and never "not liked".
func readLiked(ctx context.Context, issuer RESTIssuer, media domain.MediaID) (bool, error) {
	_, raw, err := restDo(ctx, issuer, restRequest{
		endpoint: fmt.Sprintf(mediaInfoEndpoint, media.String()),
		label:    "media_info",
		referer:  postReferer(media),
		idsInURL: true,
	})
	if err != nil {
		return false, likeFailure(err)
	}
	var page struct {
		Items []struct {
			PK       flexID `json:"pk"`
			HasLiked *bool  `json:"has_liked"`
		} `json:"items"`
	}
	if json.Unmarshal(raw, &page) != nil || len(page.Items) != 1 || page.Items[0].HasLiked == nil ||
		domain.CanonicalMediaID(page.Items[0].PK.String()) != media.String() {
		return false, domain.Classify(domain.ErrUpstreamRejected,
			errors.New("media_info did not say whether that post is liked"))
	}
	return *page.Items[0].HasLiked, nil
}

// likeFailure tells, for the state read, a refusal and an action block from an answer that proves nothing.
func likeFailure(err error) error {
	if errors.Is(err, errWebSessionID) {
		return domain.Classify(domain.ErrUnavailable, err)
	}
	var answered *restAnswered
	if !errors.As(err, &answered) {
		return err
	}
	if reason := blockReason(answered.status, answered.body); reason != "" {
		return &domain.ActionBlocked{Reason: reason, Err: err}
	}
	return domain.Classify(domain.ErrNotPosted, err)
}

// SetLiked runs on a context detached from the caller's, so that a caller hanging up cannot
// make a clean answer ambiguous.
func (b *Bridge) SetLiked(ctx context.Context, target domain.LikeTarget, liked bool) error {
	if err := b.docs.Problem(); err != nil {
		return err
	}
	var d webDoc
	switch {
	case target.IsStory() && liked:
		d = storyLikeDoc(b.docs.StoryLike)
	case target.IsStory():
		d = storyUnlikeDoc(b.docs.StoryUnlike)
	case liked:
		d = likeDoc(b.docs.Like)
	default:
		d = unlikeDoc(b.docs.Unlike)
	}
	if d.docID == "" {
		return d.unconfigured()
	}
	issuer, err := b.rawDocs()
	if err != nil {
		return err
	}
	own := b.ownFBID()
	if own == 0 {
		return domain.Classify(domain.ErrUnavailable, errors.New("the account's own id is not known yet"))
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), likeTimeout)
	defer cancel()
	page := postReferer(target.Media)
	if target.IsStory() {
		frame, err := b.storyBeforeLike(ctx, issuer, target)
		if err != nil {
			b.checkRejected(ctx, err)
			return err
		}
		if frame.liked != nil && *frame.liked == liked {
			return nil // The web client's one button would now do the opposite.
		}
		page = frame.page
	}
	actor := strconv.FormatInt(own, 10)
	if live, ok := issuer.(sessionDocs); ok {
		live.actor = actor
		issuer = live
	}
	err = setLiked(ctx, issuer, d, target.Media, actor, page)
	b.checkRejected(ctx, err)
	return err
}

// Liked reads this account's own like on a post or a story frame.
func (b *Bridge) Liked(ctx context.Context, target domain.LikeTarget) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, likeTimeout)
	defer cancel()
	if target.IsStory() {
		return b.storyLiked(ctx, target)
	}
	issuer, err := b.rawREST()
	if err != nil {
		return false, err
	}
	liked, err := readLiked(ctx, issuer, target.Media)
	b.checkRejected(ctx, err)
	return liked, err
}

package instameow

// This account's own like on one post or story frame, and the sender of every act of its own
// (own_acts.go). The writes are the web client's own GraphQL documents, sent as its reads are (docs.go), because the older REST address answers 404. Whether a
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

	// actTimeout is below the write bridge's own 15 s, so that bridge hears what happened.
	actTimeout = 10 * time.Second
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

// setLiked sends one like or unlike, as the account `actor`.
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
	return sendAct(ctx, issuer, d, variables, page)
}

// sendAct sends one act, once. It has its own sender because graphqlDoc refuses a mutation, so that
// no read can become one. ErrNotPosted means Instagram refused; any other failure may have taken effect.
func sendAct(ctx context.Context, issuer DocIssuer, d webDoc, variables any, page string) error {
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
	reason, refused := objectionTo(d, status, raw)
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
	// Fixed text: what Instagram or the transport says may name the post or the account.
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
	case refused, status >= 400 && status < 500 && !errors.Is(err, domain.ErrStaleQuery):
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

// takenIn is the answer's own word on whether the act was taken, or nil: `has_liked`, a story's
// `status`, a follow's `friendship_status`, the new comment. Without it no answer is a success.
func takenIn(raw []byte, d webDoc) *bool {
	var answer struct {
		Data map[string]json.RawMessage `json:"data"`
	}
	var result struct {
		Status any `json:"status"`
		Media  struct {
			HasLiked *bool `json:"has_liked"`
		} `json:"media"`
		Friendship friendshipWire `json:"friendship_status"`
		Comment    struct {
			PK   flexID  `json:"pk"`
			Text *string `json:"text"`
		} `json:"comment"`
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
	case EnvFollowDocID:
		if following, requested, said := result.Friendship.read(); said {
			taken := following || requested
			return &taken
		}
	case EnvCommentDocID:
		if _, err := domain.ParseCommentID(result.Comment.PK.String()); err == nil && result.Comment.Text != nil {
			taken := true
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

// actor is what one act needs before it is sent: the issuer and the account's own id.
func (b *Bridge) actor(d webDoc) (DocIssuer, string, error) {
	if d.docID == "" {
		return nil, "", d.unconfigured()
	}
	issuer, err := b.rawDocs()
	if err != nil {
		return nil, "", err
	}
	own := b.ownFBID()
	if own == 0 {
		return nil, "", domain.Classify(domain.ErrUnavailable, errors.New("the account's own id is not known yet"))
	}
	return issuer, strconv.FormatInt(own, 10), nil
}

// asSelf marks what is sent as the account's own act (sessionDocs.actor).
func asSelf(issuer DocIssuer, actor string) DocIssuer {
	if live, ok := issuer.(sessionDocs); ok {
		live.actor = actor
		return live
	}
	return issuer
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
	issuer, actor, err := b.actor(d)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), actTimeout)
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
	err = setLiked(ctx, asSelf(issuer, actor), d, target.Media, actor, page)
	b.checkRejected(ctx, err)
	return err
}

// Liked reads this account's own like on a post or a story frame.
func (b *Bridge) Liked(ctx context.Context, target domain.LikeTarget) (bool, error) {
	ctx, cancel := context.WithTimeout(ctx, actTimeout)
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

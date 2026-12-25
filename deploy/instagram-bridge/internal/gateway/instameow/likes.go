package instameow

// This account's own like on one post. The two writes are the web client's own GraphQL documents,
// sent as its reads are (docs.go), because the older REST address answers 404. Whether a post is
// liked is a REST read.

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
func setLiked(ctx context.Context, issuer DocIssuer, d webDoc, media domain.MediaID, actor string) error {
	liked := d.env == EnvLikeDocID
	input := likeInput{MediaID: media.String(), ActorID: actor, ClientMutationID: "1"}
	if liked {
		input.ContainerModule = "single_post"
	}
	payload, err := json.Marshal(map[string]any{"include_hidden_likes_string_variant": false, "input": input})
	if err != nil {
		return err
	}
	ctx, span := startUpstream(ctx, "instagram.graphql "+d.friendlyName,
		attribute.String("instagram.graphql.document", d.friendlyName))
	defer span.End()
	resp, raw, err := issuer.MakeDocRequest(ctx, d.endpoint, postReferer(media), d.friendlyName, d.docID, payload)
	status := 0
	if resp != nil {
		status = resp.StatusCode
	}
	reason := blockReason(status, raw)
	if reason == "" && bytes.Contains(raw, []byte("feedback_required")) {
		reason = domain.BlockFeedbackRequired // a GraphQL error names it deeper in the answer
	}
	is := likedIn(raw, d.root)
	if status == http.StatusOK && is != nil && *is == liked {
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

// likedIn is the answer's own word on whether the post is liked, or nil. Without it no answer is
// a success.
func likedIn(raw []byte, root string) *bool {
	var answer struct {
		Data map[string]struct {
			Media struct {
				HasLiked *bool `json:"has_liked"`
			} `json:"media"`
		} `json:"data"`
	}
	if json.Unmarshal(raw, &answer) != nil {
		return nil
	}
	return answer.Data[root].Media.HasLiked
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
func (b *Bridge) SetLiked(ctx context.Context, media domain.MediaID, liked bool) error {
	if err := b.docs.Problem(); err != nil {
		return err
	}
	d := unlikeDoc(b.docs.Unlike)
	if liked {
		d = likeDoc(b.docs.Like)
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
	actor := strconv.FormatInt(own, 10)
	if live, ok := issuer.(sessionDocs); ok {
		live.actor = actor
		issuer = live
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), likeTimeout)
	defer cancel()
	err = setLiked(ctx, issuer, d, media, actor)
	b.checkRejected(ctx, err)
	return err
}

// Liked reads this account's own like on a post.
func (b *Bridge) Liked(ctx context.Context, media domain.MediaID) (bool, error) {
	issuer, err := b.rawREST()
	if err != nil {
		return false, err
	}
	ctx, cancel := context.WithTimeout(ctx, likeTimeout)
	defer cancel()
	liked, err := readLiked(ctx, issuer, media)
	b.checkRejected(ctx, err)
	return liked, err
}

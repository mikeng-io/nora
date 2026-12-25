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
		friendlyName: "usePolarisLikeMediaLikeMutation", endpoint: graphqlQueryEndpoint,
		docID: docID, env: EnvLikeDocID, label: "media_like", root: "xdt_mark_media_like",
	}
}

func unlikeDoc(docID string) webDoc {
	return webDoc{
		friendlyName: "usePolarisLikeMediaUnlikeMutation", endpoint: graphqlQueryEndpoint,
		docID: docID, env: EnvUnlikeDocID, label: "media_unlike", root: "xdt_api__v1__media__media_id__unlike",
	}
}

// setLiked sends one like or unlike, once. It has its own sender because graphqlDoc refuses a
// mutation, so that no read can become one. ErrNotPosted means that Instagram refused; any other
// failure may have taken effect.
func setLiked(ctx context.Context, issuer DocIssuer, d webDoc, media domain.MediaID) error {
	vars := map[string]string{"media_id": media.String()}
	if d.env == EnvLikeDocID {
		vars["container_module"] = "single_post"
	}
	payload, err := json.Marshal(vars)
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
	_, _, err = graphqlAnswer(span, d.label, resp, raw, err, &d)
	if err == nil {
		return nil
	}
	// Fixed text: what Instagram or the transport says may name the post.
	failed := &fixedTextError{msg: fmt.Sprintf("%s failed (HTTP %d)", d.label, status), cause: err}
	switch {
	case errors.Is(err, domain.ErrNeedsHuman):
		return failed
	case reason != "":
		return &domain.ActionBlocked{Reason: reason, Err: failed}
	case status >= 400 && status < 500 && !errors.Is(err, domain.ErrStaleQuery):
		// Also a 404, which is about the address or the document and says nothing of the post.
		return domain.Classify(domain.ErrNotPosted, failed)
	case errors.Is(err, domain.ErrStaleQuery) && !refusedDocument(d, raw):
		// A 200 without the expected result and without a word about the document proves nothing.
		return domain.Classify(domain.ErrUpstreamRejected, &fixedTextError{msg: failed.msg})
	}
	return failed
}

func refusedDocument(d webDoc, raw []byte) bool {
	_, refused := d.staleIn(raw)
	return refused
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
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), likeTimeout)
	defer cancel()
	err = setLiked(ctx, issuer, d, media)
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

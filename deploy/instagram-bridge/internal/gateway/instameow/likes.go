package instameow

// This account's own like on one post. The library has neither call, so both go through
// restDo. The shapes are not confirmed against Instagram; a first live test settles them.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"time"

	"instagram-bridge/internal/domain"
)

const (
	likeEndpoint      = "https://www.instagram.com/api/v1/web/likes/%s/like/"
	unlikeEndpoint    = "https://www.instagram.com/api/v1/web/likes/%s/unlike/"
	mediaInfoEndpoint = "https://www.instagram.com/api/v1/media/%s/info/"

	// likeTimeout is below the write bridge's own 15 s, so that bridge hears what happened.
	likeTimeout = 10 * time.Second
)

// setLiked sends one like or unlike. ErrUnavailable means nothing was sent, ErrNotPosted that
// Instagram refused; any other failure may have taken effect.
func setLiked(ctx context.Context, issuer RESTIssuer, media domain.MediaID, liked bool) error {
	req := restRequest{
		method:   http.MethodPost,
		endpoint: fmt.Sprintf(likeEndpoint, media.String()),
		label:    "media_like",
		referer:  postReferer(media),
		webForm:  true,
		idsInURL: true,
	}
	if !liked {
		req.endpoint, req.label = fmt.Sprintf(unlikeEndpoint, media.String()), "media_unlike"
	}
	_, raw, err := restDo(ctx, issuer, req)
	if err != nil {
		return likeFailure(err)
	}
	var answer struct {
		Status string `json:"status"`
	}
	if json.Unmarshal(raw, &answer) != nil || answer.Status != "ok" {
		return domain.Classify(domain.ErrUpstreamRejected, errors.New(req.label+" did not answer ok"))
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

// likeFailure tells a refusal and an action block from an answer that proves nothing.
func likeFailure(err error) error {
	if errors.Is(err, errWebSessionID) || errors.Is(err, errWebFormTokens) {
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
	issuer, err := b.rawREST()
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), likeTimeout)
	defer cancel()
	err = setLiked(ctx, issuer, media, liked)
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

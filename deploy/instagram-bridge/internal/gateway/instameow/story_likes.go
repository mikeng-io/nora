package instameow

// This account's own like on one frame of a story. The web client's story viewer sends its own two
// documents, and reads `has_liked` off the story it shows, through the read this bridge already has.

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"time"

	"instagram-bridge/internal/domain"
)

// storyReadTimeout leaves the like itself most of likeTimeout.
const storyReadTimeout = 4 * time.Second

func storyLikeDoc(docID string) webDoc {
	return webDoc{
		friendlyName: "usePolarisStoriesV4LikeMutationLikeMutation", endpoint: graphqlAPIEndpoint,
		docID: docID, env: EnvStoryLikeDocID, label: "story_like", root: "xig_send_story_like",
	}
}

func storyUnlikeDoc(docID string) webDoc {
	return webDoc{
		friendlyName: "usePolarisStoriesV4LikeMutationUnlikeMutation", endpoint: graphqlAPIEndpoint,
		docID: docID, env: EnvStoryUnlikeDocID, label: "story_unlike", root: "xig_unsend_story_like",
	}
}

// storyFrameNow is what the owner's current story says of one frame.
type storyFrameNow struct {
	page  string // the address the viewer shows the frame at
	liked *bool  // nil when the read did not say
}

// readStoryFrame finds one frame in its owner's current story, marking nothing seen. A frame that
// ended, was taken down or is shared with a chosen few is ErrNotFound.
func readStoryFrame(
	ctx context.Context, issuer DocIssuer, docID string, target domain.LikeTarget,
) (storyFrameNow, error) {
	if docID == "" {
		return storyFrameNow{}, storyDoc("").unconfigured()
	}
	watched := &blockWatch{DocIssuer: issuer}
	story, err := readStory(ctx, watched, docID, target.Owner)
	if err != nil {
		// Fixed text: the read's own names the account.
		failed := &fixedTextError{msg: "story query failed", cause: err}
		if sentinel := humanSentinel(err); sentinel != nil {
			failed.msg = "story query: " + sentinel.Error()
		} else if watched.reason != "" && !errors.Is(err, domain.ErrNeedsHuman) {
			return storyFrameNow{}, &domain.ActionBlocked{Reason: watched.reason, Err: failed}
		}
		return storyFrameNow{}, failed
	}
	for _, item := range story.Items {
		if domain.CanonicalMediaID(item.ID) != target.Media.String() {
			continue
		}
		page := restOrigin + "/"
		if username, err := domain.ParseUsername(story.Username); err == nil {
			page += "stories/" + username.String() + "/" + target.Media.String() + "/"
		}
		return storyFrameNow{page: page, liked: item.HasLiked}, nil
	}
	return storyFrameNow{}, domain.Classify(domain.ErrNotFound, errors.New("that story is not up any more"))
}

// blockWatch keeps the action block an answer names, which a read's own error leaves out.
type blockWatch struct {
	DocIssuer
	reason string
}

func (w *blockWatch) MakeDocRequest(
	ctx context.Context, endpoint, referer, friendlyName, docID string, variables []byte,
) (*http.Response, []byte, error) {
	resp, raw, err := w.DocIssuer.MakeDocRequest(ctx, endpoint, referer, friendlyName, docID, variables)
	if resp != nil {
		w.reason = docBlockReason(resp.StatusCode, withoutData(raw))
	}
	return resp, raw, err
}

// withoutData is an answer without its `data`, which holds people's own words, and nothing of one
// that is no JSON object.
func withoutData(raw []byte) []byte {
	var answer map[string]json.RawMessage
	if json.Unmarshal(raw, &answer) != nil {
		return nil
	}
	delete(answer, "data")
	rest, _ := json.Marshal(answer) // of parts that have just been read
	return rest
}

// storyBeforeLike looks at the frame before a like of it is sent, as the viewer does. When that
// fails without a word against the account, nothing was sent, so the like certainly did not happen.
func (b *Bridge) storyBeforeLike(
	ctx context.Context, issuer DocIssuer, target domain.LikeTarget,
) (storyFrameNow, error) {
	ctx, cancel := context.WithTimeout(ctx, storyReadTimeout)
	defer cancel()
	frame, err := readStoryFrame(ctx, issuer, b.docs.Story, target)
	var blocked *domain.ActionBlocked
	if err == nil || errors.As(err, &blocked) || errors.Is(err, domain.ErrNeedsHuman) ||
		errors.Is(err, domain.ErrNotFound) || errors.Is(err, domain.ErrUnsupported) {
		return frame, err
	}
	return frame, domain.Classify(domain.ErrUnavailable, err)
}

// storyLiked reads this account's own like on a frame. A read that does not say is a failed one.
func (b *Bridge) storyLiked(ctx context.Context, target domain.LikeTarget) (bool, error) {
	if err := b.docs.Problem(); err != nil {
		return false, err
	}
	issuer, err := b.rawDocs()
	if err != nil {
		return false, err
	}
	frame, err := readStoryFrame(ctx, issuer, b.docs.Story, target)
	b.checkRejected(ctx, err)
	if err == nil && frame.liked == nil {
		err = domain.Classify(domain.ErrUpstreamRejected, errors.New("the story does not say whether it is liked"))
	}
	return err == nil && *frame.liked, err
}

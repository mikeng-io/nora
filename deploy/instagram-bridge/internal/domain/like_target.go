package domain

import (
	"errors"
	"regexp"
	"strconv"
	"strings"
)

// LikeTarget is what this account can like: a post, or one frame of an account's story.
type LikeTarget struct {
	Media MediaID
	// Owner is the account whose story holds the frame, and zero for a post. A frame can be read
	// only through its owner's story.
	Owner IGID
}

// IsStory tells a frame of a story from a post.
func (t LikeTarget) IsStory() bool { return !t.Owner.IsZero() }

// A story frame as Instagram writes its own id, `<media id>_<owner igid>`, in one spelling only.
var storyFramePattern = regexp.MustCompile(`^([1-9][0-9]{0,19})_([1-9][0-9]{0,18})$`)

// ParseLikeTarget reads `post:<shortcode>` or `story:<media id>_<owner igid>`. No error quotes the
// input, which names somebody's post.
func ParseLikeTarget(s string) (LikeTarget, error) {
	if raw, ok := strings.CutPrefix(s, "post:"); ok {
		code, err := ParseShortcode(raw)
		if err != nil {
			return LikeTarget{}, err
		}
		media, err := code.MediaID()
		return LikeTarget{Media: media}, err
	}
	raw, _ := strings.CutPrefix(s, "story:")
	if ids := storyFramePattern.FindStringSubmatch(raw); ids != nil && raw != s {
		media, err := strconv.ParseUint(ids[1], 10, 64)
		if owner, ok := parsePositive(ids[2]); ok && err == nil {
			return LikeTarget{Media: MediaID{n: media}, Owner: IGID{n: owner}}, nil
		}
	}
	return LikeTarget{}, Classify(ErrInvalidID, errors.New(
		"the target must be post:<shortcode> or story:<media id>_<owner igid>"))
}

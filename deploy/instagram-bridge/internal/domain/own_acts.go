package domain

// What this account may follow and comment on, and the words of a comment of its own. No error
// quotes the input, which names somebody or holds her words.

import (
	"errors"
	"regexp"
	"strings"
	"unicode/utf8"
)

// MaxOwnCommentRunes is the longest comment of her own, the write bridge's own bound.
const MaxOwnCommentRunes = 320

// ErrInvalidOwnComment is a comment with nothing to say, too much, or not UTF-8.
var ErrInvalidOwnComment = refine(ErrInvalidID, "a comment must be 1 to 320 characters of UTF-8")

var accountTargetPattern = regexp.MustCompile(`^account:([0-9]{1,19})$`)

// ParseFollowTarget reads `account:<id>`.
func ParseFollowTarget(s string) (IGID, error) {
	if m := accountTargetPattern.FindStringSubmatch(s); m != nil {
		if n, ok := parsePositive(m[1]); ok {
			return IGID{n: n}, nil
		}
	}
	return IGID{}, Classify(ErrInvalidID, errors.New("the target must be account:<id>"))
}

// ParseCommentTarget reads `post:<shortcode>`; a story takes no comment.
func ParseCommentTarget(s string) (MediaID, error) {
	target, err := ParseLikeTarget(s)
	if err == nil && target.IsStory() {
		err = Classify(ErrInvalidID, errors.New("the target must be post:<shortcode>"))
	}
	return target.Media, err
}

// ParseOwnComment accepts the words as they are: what was signed is what is posted.
func ParseOwnComment(s string) (string, error) {
	if !utf8.ValidString(s) || strings.TrimSpace(s) == "" || utf8.RuneCountInString(s) > MaxOwnCommentRunes {
		return "", ErrInvalidOwnComment
	}
	return s, nil
}

package main

import (
	"fmt"
	"regexp"
	"strings"

	gateway "instagram-bridge/internal/gateway/instameow"
)

// The doc_ids are configuration, never constants: Instagram's web builds rotate them. Unset, that
// call answers 501 naming the variable, and so does one that is no decimal id: a typo must not
// quietly become a different request.
var docIDPattern = regexp.MustCompile(`^[0-9]+$`)

// queryDocsFromEnv reads the ids through getenv. problems names each
// variable that was set and did not parse.
func queryDocsFromEnv(getenv func(string) string) (gateway.QueryDocs, []string) {
	var problems []string
	read := func(name string) string {
		v := strings.TrimSpace(getenv(name))
		if v != "" && !docIDPattern.MatchString(v) {
			problems = append(problems, fmt.Sprintf("%s must be a decimal doc_id", name))
			return ""
		}
		return v
	}
	docs := gateway.QueryDocs{
		Story:    read(gateway.EnvStoryDocID),
		Timeline: read(gateway.EnvTimelineDocID),
		Like:     read(gateway.EnvLikeDocID),
		Unlike:   read(gateway.EnvUnlikeDocID),

		StoryLike:   read(gateway.EnvStoryLikeDocID),
		StoryUnlike: read(gateway.EnvStoryUnlikeDocID),

		Follow:  read(gateway.EnvFollowDocID),
		Comment: read(gateway.EnvCommentDocID),
	}
	// All of them then answer 501 (QueryDocs.Problem); said here too, at
	// start, where an operator reads it.
	if err := docs.Problem(); err != nil {
		problems = append(problems, err.Error())
	}
	return docs, problems
}

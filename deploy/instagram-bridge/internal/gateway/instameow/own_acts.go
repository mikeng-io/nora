package instameow

// This account's own follow of one account and comment on one post, sent as a like is (likes.go),
// in the variables the web client's two documents declare; Relay drops every other one. Whether an
// account is followed is read off its profile, by the document the account read already sends.

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"

	"instagram-bridge/internal/domain"

	"go.mau.fi/mautrix-meta/pkg/instameow/slidetypes"
)

func followDoc(docID string) webDoc {
	return webDoc{
		friendlyName: "usePolarisFollowMutation", endpoint: graphqlAPIEndpoint,
		docID: docID, env: EnvFollowDocID, label: "user_follow", root: "xdt_create_friendship",
	}
}

func commentDoc(docID string) webDoc {
	return webDoc{
		friendlyName: "PolarisPostCommentInputRevampedMutation", endpoint: graphqlAPIEndpoint,
		docID: docID, env: EnvCommentDocID, label: "media_comment", root: "xig_comment_create",
	}
}

type followVariables struct {
	TargetUserID    string `json:"target_user_id"`
	ContainerModule string `json:"container_module"`
	// NavChain is the pages a browser walked through, and empty when its client has none.
	NavChain string `json:"nav_chain"`
}

type commentVariables struct {
	Data struct {
		CommentText string `json:"comment_text"`
		MediaID     string `json:"media_id"`
	} `json:"data"`
	// RootConnections are the client's own lists to add the comment to; a bridge shows none.
	RootConnections []string `json:"root_connections"`
}

// ownAct sends one act that needs no look first, detached from the caller as a like is.
func (b *Bridge) ownAct(ctx context.Context, d webDoc, variables any, page string) error {
	if err := b.docs.Problem(); err != nil {
		return err
	}
	issuer, actor, err := b.actor(d)
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), actTimeout)
	defer cancel()
	err = sendAct(ctx, asSelf(issuer, actor), d, variables, page)
	b.checkRejected(ctx, err)
	return err
}

// Follow follows one account; a private one is asked.
func (b *Bridge) Follow(ctx context.Context, account domain.IGID) error {
	variables := followVariables{TargetUserID: account.String(), ContainerModule: "profile"}
	return b.ownAct(ctx, followDoc(b.docs.Follow), variables, restOrigin+"/")
}

// CommentOn writes one top-level comment on a post.
func (b *Bridge) CommentOn(ctx context.Context, media domain.MediaID, text string) error {
	variables := commentVariables{RootConnections: []string{}}
	variables.Data.CommentText, variables.Data.MediaID = text, media.String()
	return b.ownAct(ctx, commentDoc(b.docs.Comment), variables, postReferer(media))
}

// objectionTo is what an answer says against an act: an action block, or a refusal by name. A
// follow's and a comment's `data` holds people's own words, which are never read as a block.
func objectionTo(d webDoc, status int, raw []byte) (block string, refused bool) {
	if d.env != EnvFollowDocID && d.env != EnvCommentDocID {
		return docBlockReason(status, raw), false
	}
	block, refused = namedObjection(d.env, raw)
	if plain := docBlockReason(status, withoutData(raw)); plain != "" {
		block = plain
	}
	return block, refused
}

// namedObjection reads the errors as the web client's own code does.
func namedObjection(env string, raw []byte) (block string, refused bool) {
	var answer struct {
		Errors []struct {
			Message     string `json:"message"`
			Description string `json:"description"`
			Exception   string `json:"exception_name"`
			Extensions  struct {
				Code any `json:"code"`
			} `json:"extensions"`
		} `json:"errors"`
	}
	if json.Unmarshal(raw, &answer) != nil {
		return "", false
	}
	for _, e := range answer.Errors {
		var dialog struct {
			Action string `json:"feedback_action"`
		}
		if json.Unmarshal([]byte(e.Description), &dialog) == nil && dialog.Action != "" {
			block = domain.BlockSentry
		}
		code, _ := e.Extensions.Code.(string)
		if env == EnvFollowDocID {
			// "Do you know this person?" is Instagram saying no; it is never bypassed.
			refused = refused || e.Message == "growth_friction_dialog" ||
				e.Exception == "GrowthFrictionException" || strings.HasSuffix(code, "GROWTH_FRICTION")
			continue
		}
		if i := strings.LastIndex(code, "__"); i >= 0 {
			code = code[i+2:]
		}
		switch code {
		case "COMMENT_RATE_LIMIT":
			block = domain.BlockRateLimited
		case "BLOCKED_BY_IAF":
			block = domain.BlockSpam
		case "COMMENTS_DISABLED", "DUPLICATE", "NON_MENTIONABLE_USERS", "NOT_IN_COMMENT_AUDIENCE":
			refused = true
		}
	}
	return block, refused
}

// friendshipWire is Instagram's `friendship_status`, as far as a follow is concerned.
type friendshipWire struct {
	Following       *bool `json:"following"`
	OutgoingRequest *bool `json:"outgoing_request"`
}

// read is the two answers, and whether the wire gave both.
func (f friendshipWire) read() (following, requested, said bool) {
	if f.Following == nil || f.OutgoingRequest == nil {
		return false, false, false
	}
	return *f.Following, *f.OutgoingRequest, true
}

// graphqlWatch keeps the action block an answer names, as blockWatch does for a document.
type graphqlWatch struct {
	GraphQLIssuer
	reason string
}

func (w *graphqlWatch) MakeGraphQLRequest(
	ctx context.Context, name string, variables any,
) (*http.Response, []byte, error) {
	resp, raw, err := w.GraphQLIssuer.MakeGraphQLRequest(ctx, name, variables)
	if resp != nil {
		w.reason = docBlockReason(resp.StatusCode, withoutData(raw))
	}
	return resp, raw, err
}

// Following reads it off the account's profile. An answer about another account, or one without
// both fields, is a failed read and never "not followed".
func (b *Bridge) Following(ctx context.Context, account domain.IGID) (following, requested bool, err error) {
	ctx, cancel := context.WithTimeout(ctx, actTimeout)
	defer cancel()
	issuer, err := b.rawGraphQL()
	if err != nil {
		return false, false, err
	}
	watched := &graphqlWatch{GraphQLIssuer: issuer}
	_, raw, err := graphql(ctx, watched, "PolarisProfilePageContentQuery", "friendship read",
		slidetypes.MakeProfilePageRequest(account.String()))
	b.checkRejected(ctx, err)
	if err != nil {
		// Fixed text: the read's own may name the account.
		failed := &fixedTextError{msg: "friendship read failed", cause: err}
		if sentinel := humanSentinel(err); sentinel != nil {
			failed.msg = "friendship read: " + sentinel.Error()
		} else if watched.reason != "" && !errors.Is(err, domain.ErrNeedsHuman) {
			return false, false, &domain.ActionBlocked{Reason: watched.reason, Err: failed}
		}
		return false, false, failed
	}
	var page struct {
		Data struct {
			User *struct {
				ID         flexID         `json:"id"`
				PK         flexID         `json:"pk"`
				Friendship friendshipWire `json:"friendship_status"`
			} `json:"user"`
		} `json:"data"`
	}
	if json.Unmarshal(raw, &page) == nil && page.Data.User != nil {
		user, asked := page.Data.User, account.String()
		if following, requested, said := user.Friendship.read(); said &&
			(user.PK.String() == asked || user.ID.String() == asked) {
			return following, requested, nil
		}
	}
	return false, false, domain.Classify(domain.ErrUpstreamRejected,
		errors.New("the profile did not say whether that account is followed"))
}

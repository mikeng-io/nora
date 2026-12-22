package instameow

// Who an item tags (`usertags.in[].user.username`) and whom a story sticker mentions.
// The shapes are Instagram's publicly documented ones, not confirmed on this bridge's
// documents, so another shape never fails a page and is never read as "nobody".

import (
	"encoding/json"
	"slices"
	"strings"

	"instagram-bridge/internal/domain"
)

func carried(raw json.RawMessage) bool { return len(raw) != 0 && string(raw) != "null" }

// usertagsOf reads `{"in": [{"user": {"username": ...}}]}`.
func usertagsOf(raw json.RawMessage) domain.Tags {
	if !carried(raw) {
		return domain.Tags{State: domain.TagsNotCarried}
	}
	var obj struct {
		In json.RawMessage `json:"in"`
	}
	if json.Unmarshal(raw, &obj) != nil || !carried(obj.In) {
		return domain.Tags{State: domain.TagsUnreadable}
	}
	return userList(obj.In)
}

// reelMentionsOf reads `[{"user": {"username": ...}}]`.
func reelMentionsOf(raw json.RawMessage) domain.Tags {
	if !carried(raw) {
		return domain.Tags{State: domain.TagsNotCarried}
	}
	return userList(raw)
}

func userList(raw json.RawMessage) domain.Tags {
	var entries []json.RawMessage
	if json.Unmarshal(raw, &entries) != nil {
		return domain.Tags{State: domain.TagsUnreadable}
	}
	out := domain.Tags{State: domain.TagsNone}
	for _, entry := range entries {
		var e struct {
			User struct {
				Username string `json:"username"`
			} `json:"user"`
		}
		if json.Unmarshal(entry, &e) != nil {
			e.User.Username = ""
		}
		addHandle(&out, e.User.Username)
	}
	return out
}

// bloksMentionsOf reads each sticker's
// `bloks_sticker.sticker_data.ig_mention.username`. A list of other stickers
// only says nothing about mentions.
func bloksMentionsOf(raw json.RawMessage) domain.Tags {
	if !carried(raw) {
		return domain.Tags{State: domain.TagsNotCarried}
	}
	var entries []json.RawMessage
	if json.Unmarshal(raw, &entries) != nil {
		return domain.Tags{State: domain.TagsUnreadable}
	}
	out := domain.Tags{State: domain.TagsNone}
	others := false
	for _, entry := range entries {
		var e struct {
			Sticker struct {
				Data struct {
					Mention json.RawMessage `json:"ig_mention"`
				} `json:"sticker_data"`
			} `json:"bloks_sticker"`
		}
		if json.Unmarshal(entry, &e) != nil {
			addHandle(&out, "")
			continue
		}
		if !carried(e.Sticker.Data.Mention) {
			others = true
			continue
		}
		var mention struct {
			Username string `json:"username"`
		}
		if json.Unmarshal(e.Sticker.Data.Mention, &mention) != nil {
			mention.Username = ""
		}
		addHandle(&out, mention.Username)
	}
	if others && out.State == domain.TagsNone {
		out.State = domain.TagsNotCarried
	}
	return out
}

// addHandle adds one entry's handle. An entry that is not a handle leaves the
// list unreadable unless another one names somebody.
func addHandle(out *domain.Tags, raw string) {
	name, err := domain.ParseUsername(raw)
	if err != nil {
		if out.State != domain.TagsSome {
			out.State = domain.TagsUnreadable
		}
		return
	}
	out.State = domain.TagsSome
	if handle := strings.ToLower(name.String()); !slices.Contains(out.Handles, handle) {
		out.Handles = append(out.Handles, handle)
	}
}

// acrossPictures joins a carousel's pictures, which are separate facts: one
// picture that was not read keeps the whole from saying "nobody".
func acrossPictures(pictures []domain.Tags) domain.Tags {
	if len(pictures) == 0 {
		return domain.Tags{State: domain.TagsNotCarried}
	}
	return join(pictures, domain.TagsSome, domain.TagsUnreadable, domain.TagsNotCarried, domain.TagsNone)
}

// acrossStickers joins a frame's two mention fields, which carry the same
// fact: one of them saying "empty" answers for an absent other.
func acrossStickers(fields ...domain.Tags) domain.Tags {
	return join(fields, domain.TagsSome, domain.TagsUnreadable, domain.TagsNone, domain.TagsNotCarried)
}

// join unions the handles and takes the first state of `order` any part has.
func join(parts []domain.Tags, order ...domain.TagState) domain.Tags {
	var out domain.Tags
	for _, p := range parts {
		for _, h := range p.Handles {
			if !slices.Contains(out.Handles, h) {
				out.Handles = append(out.Handles, h)
			}
		}
	}
	for _, state := range order {
		if slices.ContainsFunc(parts, func(p domain.Tags) bool { return p.State == state }) {
			out.State = state
			break
		}
	}
	return out
}

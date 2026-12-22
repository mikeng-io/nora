package instameow

import (
	"encoding/json"
	"slices"
	"testing"

	"instagram-bridge/internal/domain"
)

func wantTags(t *testing.T, got domain.Tags, state domain.TagState, handles ...string) {
	t.Helper()
	if got.State != state || !slices.Equal(got.Handles, handles) {
		t.Errorf("tags = %s %v, want %s %v", got.State, got.Handles, state, handles)
	}
}

func TestUsertagsAreReadLenientlyInFourStates(t *testing.T) {
	for _, c := range []struct {
		name, raw string
		state     domain.TagState
		handles   []string
	}{
		{"some, deduplicated", `{"in":[{"user":{"username":"Synth.A"}},{"user":{"username":"@synth.a"}},{"user":{"username":"synth_b"}}]}`,
			domain.TagsSome, []string{"synth.a", "synth_b"}},
		{"one bad entry beside a good one", `{"in":[7,{"user":{"username":"synth_b"}}]}`, domain.TagsSome, []string{"synth_b"}},
		{"none", `{"in":[]}`, domain.TagsNone, nil},
		{"absent", ``, domain.TagsNotCarried, nil},
		{"null", `null`, domain.TagsNotCarried, nil},
		{"a string", `"x"`, domain.TagsUnreadable, nil},
		{"a list", `[]`, domain.TagsUnreadable, nil},
		{"no in", `{}`, domain.TagsUnreadable, nil},
		{"in not a list", `{"in":5}`, domain.TagsUnreadable, nil},
		{"no user", `{"in":[{"position":[0,0]}]}`, domain.TagsUnreadable, nil},
		{"username not a string", `{"in":[{"user":{"username":5}}]}`, domain.TagsUnreadable, nil},
		{"not a handle", `{"in":[{"user":{"username":"two words"}}]}`, domain.TagsUnreadable, nil},
		{"null entry", `{"in":[null]}`, domain.TagsUnreadable, nil},
	} {
		t.Run(c.name, func(t *testing.T) {
			wantTags(t, usertagsOf(json.RawMessage(c.raw)), c.state, c.handles...)
		})
	}
}

func TestStoryMentionStickersAreReadFromEitherField(t *testing.T) {
	bloks := func(username string) string {
		return `{"bloks_sticker":{"sticker_data":{"ig_mention":{"username":"` + username + `"}}}}`
	}
	const poll = `{"bloks_sticker":{"sticker_data":{"poll":{}}}}`
	for _, c := range []struct {
		name, reel, stickers string
		state                domain.TagState
		handles              []string
	}{
		{"both, one person twice", `[{"user":{"username":"synth_a"}}]`, `[` + bloks("Synth_A") + `,` + bloks("synth_b") + `]`,
			domain.TagsSome, []string{"synth_a", "synth_b"}},
		{"stickers only", ``, `[` + poll + `,` + bloks("synth_b") + `]`, domain.TagsSome, []string{"synth_b"}},
		{"reel_mentions empty", `[]`, ``, domain.TagsNone, nil},
		{"sticker list empty", ``, `[]`, domain.TagsNone, nil},
		{"neither", ``, `null`, domain.TagsNotCarried, nil},
		{"another kind of sticker only", ``, `[` + poll + `]`, domain.TagsNotCarried, nil},
		{"reel_mentions a string", `"x"`, `[]`, domain.TagsUnreadable, nil},
		{"stickers a string", `[]`, `"x"`, domain.TagsUnreadable, nil},
		{"mention not an object", ``, `[{"bloks_sticker":{"sticker_data":{"ig_mention":5}}}]`, domain.TagsUnreadable, nil},
		{"sticker not an object", ``, `[5]`, domain.TagsUnreadable, nil},
	} {
		t.Run(c.name, func(t *testing.T) {
			got := acrossStickers(reelMentionsOf(json.RawMessage(c.reel)), bloksMentionsOf(json.RawMessage(c.stickers)))
			wantTags(t, got, c.state, c.handles...)
		})
	}
}

func TestCarouselPicturesAreJoinedAndAnUnreadOneNeverSaysNobody(t *testing.T) {
	picture := func(raw string) *timelineMedia { return &timelineMedia{Usertags: json.RawMessage(raw)} }
	const a, b, none = `{"in":[{"user":{"username":"synth_a"}}]}`, `{"in":[{"user":{"username":"synth_b"}}]}`, `{"in":[]}`
	for _, c := range []struct {
		name     string
		parent   string
		children []string
		state    domain.TagState
		handles  []string
	}{
		{"children merged and deduplicated", ``, []string{a, b, a}, domain.TagsSome, []string{"synth_a", "synth_b"}},
		{"parent and child", a, []string{b}, domain.TagsSome, []string{"synth_a", "synth_b"}},
		{"every child empty, silent parent", ``, []string{none, none}, domain.TagsNone, nil},
		{"one child not carried", ``, []string{none, ``}, domain.TagsNotCarried, nil},
		{"one child unreadable", ``, []string{none, `"x"`, ``}, domain.TagsUnreadable, nil},
		{"empty parent, silent children", none, []string{``}, domain.TagsNotCarried, nil},
	} {
		t.Run(c.name, func(t *testing.T) {
			node := &timelineNode{timelineMedia: *picture(c.parent)}
			for _, raw := range c.children {
				node.CarouselMedia = append(node.CarouselMedia, picture(raw))
			}
			node.CarouselMedia = append(node.CarouselMedia, nil)
			wantTags(t, node.tagged(), c.state, c.handles...)
		})
	}
}

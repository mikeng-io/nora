package bridge

// What an event of Instagram's becomes, case by case: the links a stranger's share may carry, a
// caption that imitates a media handle, where a caption is cut, tags, replies, edits and touches.

import (
	"bufio"
	"encoding/json"
	"net/url"
	"os"
	"reflect"
	"testing"
)

// told is v without what is empty, as testdata/parsed.jsonl writes it.
func told(v any) any {
	switch v := v.(type) {
	case map[string]any:
		out := map[string]any{}
		for name, part := range v {
			switch part := told(part).(type) {
			case nil:
			case bool:
				if part {
					out[name] = part
				}
			case string:
				if part != "" {
					out[name] = part
				}
			case []any:
				if len(part) > 0 {
					out[name] = part
				}
			case map[string]any:
				if len(part) > 0 {
					out[name] = part
				}
			default:
				out[name] = part
			}
		}
		return out
	case []any:
		out := make([]any, 0, len(v))
		for _, part := range v {
			out = append(out, told(part))
		}
		return out
	}
	return v
}

func TestWhatAnEventBecomes(t *testing.T) {
	file, err := os.Open("testdata/parsed.jsonl")
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	lines, cases := bufio.NewScanner(file), 0
	lines.Buffer(nil, 1<<20)
	for lines.Scan() {
		var c struct {
			Case    string
			Event   map[string]any
			Message map[string]any
		}
		if err := json.Unmarshal(lines.Bytes(), &c); err != nil {
			t.Fatal(err)
		}
		cases++
		became, err := Normalize(c.Event, "acct", everyoneKey, 1, 1730300006000)
		if err != nil {
			t.Errorf("%s: %v", c.Case, err)
			continue
		}
		if became == nil || c.Message == nil {
			if (became == nil) != (c.Message == nil) {
				t.Errorf("%s: became %v, want %v", c.Case, became, c.Message)
			}
			continue
		}
		raw, _ := json.Marshal(became.Env.Message)
		var message map[string]any
		_ = json.Unmarshal(raw, &message)
		for _, name := range []string{"sender_id", "sender_name", "conversation_type", "body", "mentions",
			"tags_everyone", "quote", "media", "message_id", "edit_of", "touch"} {
			got, want := told(map[string]any{name: message[name]}), told(map[string]any{name: c.Message[name]})
			if !reflect.DeepEqual(got, want) {
				t.Errorf("%s: %s of %v\n got %v\nwant %v", c.Case, name, c.Event["shared"], got, want)
			}
		}
	}
	if cases < 100 {
		t.Errorf("only %d cases were read", cases)
	}
}

func TestALinkWithASignInInItIsNoLink(t *testing.T) {
	link := url.URL{Scheme: "https", Host: "www.instagram.com", Path: "/reel/SynthReel01/"}
	if _, ok := ParseLink(link.String()); !ok {
		t.Fatal("the plain link was refused")
	}
	link.User = url.UserPassword("somebody", "something")
	if got, ok := ParseLink(link.String()); ok {
		t.Errorf("became %v", got)
	}
}

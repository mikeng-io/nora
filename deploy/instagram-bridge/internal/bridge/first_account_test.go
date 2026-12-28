package bridge

import (
	"context"
	"os"
	"path/filepath"
	"testing"
)

// A stranger is taken for the one command of a first account, whole, and only
// while it is asked for; a claimed account for the one that undoes it.
func TestAdmitsCommand(t *testing.T) {
	const now = int64(1_700_000_000_000)
	source := func(list, beside string) *ProjectionSource {
		dir := t.TempDir()
		for name, said := range map[string]string{
			"instagram.json": list, "instagram.first-account.json": beside,
		} {
			if said == "" {
				continue
			}
			if err := os.WriteFile(filepath.Join(dir, name), []byte(said), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		read := NewProjectionSource(dir, "instagram")
		read.Poll(context.Background())
		return read
	}
	const waits = `{"link_until_ms":1700000060000,"unlink_senders":["claimed"]}`
	open := source(`{"enabled":true}`, waits)
	said := func(sender, body string, more map[string]any) *Envelope {
		message := map[string]any{
			"body": body, "media": refsList(nil), "quote": quoteOf(nil), "edit_of": nil,
		}
		for field, value := range more {
			message[field] = value
		}
		return &Envelope{Kind: KindMessage, ConversationType: "dm", SenderID: sender, Message: message}
	}
	group := said("s", "!!!link", nil)
	group.ConversationType = "group"
	for name, c := range map[string]struct {
		env  *Envelope
		at   int64
		want bool
	}{
		"a stranger while somebody waits": {said("s", " !!!Link\n", nil), now, true},
		"once the wait is over":           {said("s", "!!!link", nil), now + 60_000, false},
		"with more words":                 {said("s", "!!!link me", nil), now, false},
		"in a group":                      {group, now, false},
		"with a picture": {said("s", "!!!link", map[string]any{
			"media": refsList([]map[string]any{{"media_type": "image/jpeg"}})}), now, false},
		"as an answer": {said("s", "!!!link", map[string]any{
			"quote": quoteOf(map[string]any{"text": "x"})}), now, false},
		"a stranger undoing":        {said("s", "!!!unlink", nil), now, false},
		"a claimed account undoing": {said("claimed", "!!!unlink", nil), now + 1e12, true},
	} {
		if got := open.AdmitsCommand(c.env, c.at); got != c.want {
			t.Errorf("%s: %v, want %v", name, got, c.want)
		}
	}
	for name, shut := range map[string]*ProjectionSource{
		"no source": nil, "no list": source("", waits), "nobody waits": source(`{"enabled":true}`, ""),
		"the list is off": source(`{"enabled":false}`, waits),
		"cannot be read":  source(`{"enabled":true}`, `{"link_until_ms":`),
	} {
		if shut.AdmitsCommand(said("s", "!!!link", nil), now) {
			t.Errorf("%s: a stranger was taken", name)
		}
	}
}

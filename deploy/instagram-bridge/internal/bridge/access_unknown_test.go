package bridge

import (
	"bytes"
	"context"
	"log/slog"
	"strings"
	"testing"
)

// While nobody can say which rooms are allowed, a drop is counted by reason
// and logged once an outage; a denied room stays a plain denial.
func TestSinkCountsWhatNobodyCanJudge(t *testing.T) {
	var logged bytes.Buffer
	before := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&logged, nil)))
	defer slog.SetDefault(before)
	told := func() int { return strings.Count(logged.String(), "nobody can say") }

	dir := t.TempDir()
	s := newTestSink(t, &fakeQueue{}, &fakeCompat{}, dir)
	ctx, cancel := context.WithCancel(context.Background())
	startSink(t, ctx, s)
	defer stopSink(cancel, s)
	reload := func(doc map[string]any) {
		writeProjectionDoc(t, dir, doc)
		s.projection.mtime = s.projection.mtime.Add(-1) // two writes may share an mtime
		s.projection.Poll(ctx)
	}
	withheld := map[string]any{"revision": 2, "enabled": false, "access_unknown": "settings_unloaded"}

	s.Emit(msgEvent()) // no list was ever read
	reload(withheld)
	if s.UpstreamOK() {
		t.Fatal("a withheld list must not open upstream receive")
	}
	s.Emit(msgEvent())
	s.Emit(msgEvent())
	if a, b := s.metrics.Value(accessUnknownDrops("list_unreadable")), s.metrics.Value(accessUnknownDrops("settings_unloaded")); a != 1 || b != 2 || told() != 1 {
		t.Fatalf("drops = %d unreadable, %d unloaded, told %d times", a, b, told())
	}
	reload(map[string]any{"revision": 3, "enabled": true, "rooms": []string{"other-room"}})
	s.Emit(msgEvent())
	if s.metrics.Value("admission_denied") != 1 {
		t.Fatal("a denied room is counted as denied")
	}
	reload(withheld)
	s.Emit(msgEvent())
	if told() != 2 {
		t.Fatalf("a second outage was told %d times in all, want 2", told())
	}
	if recs, _, _ := s.journal.Recover(); len(recs) != 0 {
		t.Fatal("nothing may be journaled")
	}
	if !strings.Contains(s.metrics.Render(), `nora_bridge_access_unknown_drops_total{platform="instagram",reason="settings_unloaded"} 3`) {
		t.Fatal(s.metrics.Render())
	}
	reload(map[string]any{"revision": 5, "enabled": true, "rooms": []string{"room-1"}})
	s.Emit(msgEvent())
	if recs, _, _ := s.journal.Recover(); len(recs) == 0 {
		t.Fatal("the allowed room is captured again")
	}
}

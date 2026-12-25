package bridge

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sync/atomic"
	"testing"
	"time"
)

// tornTails are the two shapes a crash leaves of a last line.
var tornTails = map[string]string{
	"half a line":                "99 deadbeef {\"type",
	"a whole line that is wrong": "99 deadbeef {\"type\":\"event\"}\n",
}

func tear(t *testing.T, path, torn string) {
	t.Helper()
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if _, err := f.WriteString(torn); err != nil {
		t.Fatal(err)
	}
}

// aDisk stands under every journal of this test. While it is full, half of a line is written and then
// no more.
func aDisk(t *testing.T) (full *atomic.Bool) {
	t.Helper()
	full = &atomic.Bool{}
	retry := JournalRetry
	JournalRetry = 20 * time.Millisecond
	syncFile = func(f *os.File) error {
		if !full.Load() {
			return f.Sync()
		}
		if st, err := f.Stat(); err == nil {
			_ = f.Truncate(st.Size() - 9)
		}
		return errors.New("no space left on device")
	}
	t.Cleanup(func() { JournalRetry, syncFile = retry, (*os.File).Sync })
	return full
}

// arrivals are the messages in Nora's queue, in order.
func (f *fakeQueue) arrivals(t *testing.T) (texts []string) {
	t.Helper()
	f.mu.Lock()
	defer f.mu.Unlock()
	for _, raw := range f.envs {
		var env Envelope
		if err := json.Unmarshal(raw, &env); err != nil {
			t.Fatal(err)
		}
		texts = append(texts, str(env.Message, "body"))
	}
	return texts
}

func eventually(t *testing.T, what string, so func() bool) {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); !so(); time.Sleep(5 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatalf("never: %s", what)
		}
	}
}

// aLife is one process of the bridge over a journal and a queue that outlive it.
type aLife struct {
	*Sink
	end func()
}

func live(t *testing.T, path string, q *fakeQueue) aLife {
	t.Helper()
	dir := t.TempDir()
	writeProjection(t, dir, []string{"room-1"}, nil)
	s := newTestSink(t, q, dir)
	s.journal, _ = OpenJournal(path, 0)
	ctx, cancel := context.WithCancel(context.Background())
	startSink(t, ctx, s)
	return aLife{s, func() { stopSink(cancel, s) }}
}

func (l aLife) write(n int) {
	ev := msgEvent()
	ev["message_id"], ev["text"] = fmt.Sprintf("mid-%d", n), fmt.Sprintf("text %d", n)
	l.Emit(ev)
}

func arrive(t *testing.T, q *fakeQueue, numbers ...int) {
	t.Helper()
	want := []string{}
	for _, n := range numbers {
		want = append(want, fmt.Sprintf("text %d", n))
	}
	eventually(t, fmt.Sprint(want), func() bool { return len(q.arrivals(t)) >= len(want) })
	time.Sleep(50 * time.Millisecond) // one that comes a second time would come now
	if got := q.arrivals(t); !slices.Equal(got, want) {
		t.Fatalf("arrived %v, want %v", got, want)
	}
}

func TestALineTornByACrashCostsNoMessageAtTheNextStart(t *testing.T) {
	for name, torn := range tornTails {
		t.Run(name, func(t *testing.T) {
			path, q := filepath.Join(t.TempDir(), "j.log"), &fakeQueue{}
			one := live(t, path, q)
			one.write(1)
			arrive(t, q, 1)
			one.end()
			tear(t, path, torn)
			for n := 2; n <= 3; n++ { // the second start reads it all
				next := live(t, path, q)
				if next.NotCapturing() != "" {
					t.Fatalf("health says %q", next.NotCapturing())
				}
				next.write(n)
				arrive(t, q, []int{1, 2, 3}[:n]...)
				next.end()
			}
		})
	}
}

func TestAFullDiskCostsNoMessageAndIsToldUntilItIsMended(t *testing.T) {
	full := aDisk(t)
	path, q := filepath.Join(t.TempDir(), "j.log"), &fakeQueue{}
	one := live(t, path, q)
	one.write(1)
	arrive(t, q, 1)
	full.Store(true)
	one.write(2)
	eventually(t, "health tells it", func() bool { return one.NotCapturing() == JournalBroken })
	one.write(3)
	arrive(t, q, 1, 2, 3) // Nora hears them all the same
	time.Sleep(3 * JournalRetry)
	if one.NotCapturing() != JournalBroken {
		t.Fatal("health forgot the broken journal")
	}
	full.Store(false)
	eventually(t, "health says it is mended, with nobody writing", func() bool { return one.NotCapturing() == "" })
	one.write(4)
	arrive(t, q, 1, 2, 3, 4)
	one.end()
	next := live(t, path, q)
	defer next.end()
	arrive(t, q, 1, 2, 3, 4) // all of it is on disk, and nothing of it comes twice
	next.write(2)            // Instagram gives it again
	arrive(t, q, 1, 2, 3, 4)
	records, torn, err := next.journal.Recover()
	if err != nil || torn {
		t.Fatalf("the journal: torn=%v %v", torn, err)
	}
	events := 0
	for _, raw := range records {
		var rec struct{ Type string }
		_ = json.Unmarshal(raw, &rec)
		if rec.Type == recEvent {
			events++
		}
	}
	if events != 4 {
		t.Fatalf("%d events on disk, want 4", events)
	}
}

func TestAJournalBrokenAtTheStartIsTriedAgain(t *testing.T) {
	full := aDisk(t)
	full.Store(true)
	dir := t.TempDir()
	writeProjection(t, dir, []string{"room-1"}, nil)
	q := &fakeQueue{}
	s := newTestSink(t, q, dir)
	ctx, cancel := context.WithCancel(context.Background())
	if err := s.Start(ctx); err == nil || s.NotCapturing() != JournalBroken {
		t.Fatalf("started over a full disk: %v, health says %q", err, s.NotCapturing())
	}
	aLife{Sink: s}.write(1) // nobody knows yet what is a repeat
	full.Store(false)
	startSink(t, ctx, s)
	defer stopSink(cancel, s)
	aLife{Sink: s}.write(2)
	arrive(t, q, 2)
}

func TestMemoryHoldsSoManyAndRefusesTheNext(t *testing.T) {
	full := aDisk(t)
	j, _ := OpenJournal(filepath.Join(t.TempDir(), "j.log"), 0)
	full.Store(true)
	for n := range mostHeld {
		if held, err := j.Keep(json.RawMessage(`{}`)); !held || err != nil {
			t.Fatalf("record %d: held=%v %v", n, held, err)
		}
		if n == 3 { // the rest without a disk, which would take a while
			j.held = make([]json.RawMessage, mostHeld)
			break
		}
	}
	if held, err := j.Keep(json.RawMessage(`{}`)); held || err == nil {
		t.Fatal("memory took one more than it may")
	}
}

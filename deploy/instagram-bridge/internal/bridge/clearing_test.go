package bridge

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

type clearingLine struct {
	ID      string  `json:"id"`
	Unclear bool    `json:"unclear"`
	Days    float64 `json:"days"`
	Entry   string  `json:"entry"`
	Goes    bool    `json:"goes"`
}

// clearingCases are those all three languages share. The image is built without them.
func clearingCases(t *testing.T) (cases struct {
	Finished []struct {
		Entry, Given string
		Waiting      []string
		Finished     bool
	}
	Clearing struct {
		Given      string
		Waiting    []string
		Lines      []clearingLine
		Unfinished int
		OtherFiles []struct {
			Name string
			Days float64
			Goes bool
		} `json:"other_files"`
	}
}) {
	t.Helper()
	raw, err := os.ReadFile("../../../../tests/fixtures/bridge_clearing.json")
	if err != nil {
		if os.Getenv("IG_BRIDGE_IMAGE_BUILD") == "1" {
			t.Skip("the image is built without the shared cases")
		}
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	return cases
}

func setOf(names []string) map[string]bool {
	set := map[string]bool{}
	for _, name := range names {
		set[name] = true
	}
	return set
}

func TestAnEntryIsFinishedOnlyWhenItWasGivenAndWaitsNoMore(t *testing.T) {
	for _, c := range clearingCases(t).Finished {
		if got := isFinished(c.Entry, c.Given, setOf(c.Waiting)); got != c.Finished {
			t.Errorf("%q of %q, waiting %v: finished %v", c.Entry, c.Given, c.Waiting, got)
		}
	}
}

type clearingQueue struct {
	given   string
	waiting []string
	away    error
}

func (q *clearingQueue) Reached(context.Context) (string, map[string]bool, error) {
	return q.given, setOf(q.waiting), q.away
}

type clearingWorld struct {
	t       *testing.T
	now     time.Time
	journal *Journal
	custody *Custody
	queue   *clearingQueue
}

func newClearingWorld(t *testing.T) *clearingWorld {
	t.Helper()
	dir := t.TempDir()
	j, err := OpenJournal(filepath.Join(dir, "instagram.jsonl"), 0)
	if err != nil {
		t.Fatal(err)
	}
	c, err := NewCustody(filepath.Join(dir, "attachments"))
	if err != nil {
		t.Fatal(err)
	}
	if err := j.Probe(); err != nil {
		t.Fatal(err)
	}
	return &clearingWorld{t: t, now: time.Now(), journal: j, custody: c, queue: &clearingQueue{given: "50-0"}}
}

func (w *clearingWorld) clearing() *clearing {
	c := newClearing(w.journal, w.queue, w.custody)
	c.now = func() time.Time { return w.now }
	return c
}

func (w *clearingWorld) allow() {
	if err := os.WriteFile(filepath.Join(filepath.Dir(w.journal.path), clearingAllowed), nil, 0o600); err != nil {
		w.t.Fatal(err)
	}
}

func (w *clearingWorld) ago(days float64) time.Time {
	return w.now.Add(-time.Duration(math.Round(days*24*3600)) * time.Second)
}

func (w *clearingWorld) add(rec map[string]any) {
	raw, _ := json.Marshal(rec)
	if err := w.journal.Append(raw); err != nil {
		w.t.Fatal(err)
	}
}

func (w *clearingWorld) message(id string, days float64, entry string) {
	env := &Envelope{EventID: id, SourceKey: "source " + id, ReceivedMS: w.ago(days).UnixMilli()}
	w.add(map[string]any{"type": recEvent, "envelope": env,
		"transitions": []Transition{{Key: "k", State: id}}})
	if entry != "" {
		w.add(map[string]any{"type": recEnqueued, "event_id": id, "stream_id": entry})
	}
	w.file(AttachmentKey(id, 1), days)
}

func (w *clearingWorld) file(key string, days float64) {
	if _, err := w.custody.Put(key, strings.NewReader("generated"), "image/jpeg", "", ""); err != nil {
		w.t.Fatal(err)
	}
	w.age(key, days)
}

func (w *clearingWorld) age(key string, days float64) {
	for _, path := range []string{w.custody.binPath(key), w.custody.metaPath(key)} {
		if err := os.Chtimes(path, w.ago(days), w.ago(days)); err != nil {
			w.t.Fatal(err)
		}
	}
}

// left names the events of the journal and the marks beside them, and the files.
func (w *clearingWorld) left() (events, marks, files []string, unclear int) {
	records, _, err := w.journal.Recover()
	if err != nil {
		w.t.Fatal(err)
	}
	for _, raw := range records {
		switch line := readLine(raw); line.Type {
		case recEvent:
			events = append(events, line.Envelope.EventID)
		case recEnqueued:
			marks = append(marks, line.EventID)
		case recAmbiguous:
			unclear++
		}
	}
	entries, _ := os.ReadDir(w.custody.dir)
	for _, entry := range entries {
		if name, ok := strings.CutSuffix(entry.Name(), ".bin"); ok {
			files = append(files, name)
		}
	}
	if len(entries) != 2*len(files) {
		w.t.Errorf("%d files of %d keys", len(entries), len(files))
	}
	return events, marks, files, unclear
}

func same(t *testing.T, what string, got, want []string) {
	t.Helper()
	slices.Sort(got)
	slices.Sort(want)
	if !slices.Equal(got, want) {
		t.Errorf("%s: %v, want %v", what, got, want)
	}
}

func TestOnlyWhatIsOldAndFinishedGoesWithItsFiles(t *testing.T) {
	c := clearingCases(t).Clearing
	w := newClearingWorld(t)
	w.queue.given, w.queue.waiting = c.Given, c.Waiting
	var events, marks, files []string
	for _, line := range c.Lines {
		if line.Unclear {
			w.add(map[string]any{"type": recAmbiguous, "envelope": &Envelope{ReceivedMS: w.ago(line.Days).UnixMilli()}})
			continue
		}
		w.message(line.ID, line.Days, line.Entry)
		if !line.Goes {
			events, files = append(events, line.ID), append(files, AttachmentKey(line.ID, 1))
			if line.Entry != "" {
				marks = append(marks, line.ID)
			}
		}
	}
	for _, other := range c.OtherFiles {
		w.file(other.Name, other.Days)
		if !other.Goes {
			files = append(files, other.Name)
		}
	}
	w.allow()
	if done, err := w.clearing().once(context.Background()); !done || err != nil {
		t.Fatal(done, err)
	}
	gotEvents, gotMarks, gotFiles, unclear := w.left()
	same(t, "events", gotEvents, events)
	same(t, "marks", gotMarks, marks)
	same(t, "files", gotFiles, files)
	if unclear != 1 {
		t.Errorf("%d unclear events left", unclear)
	}
	records, _, _, _ := w.journal.Lines()
	if _, _, unfinished := sortLines(records, c.Given, setOf(c.Waiting), w.ago(7).UnixMilli()); unfinished != c.Unfinished {
		t.Errorf("%d told as unfinished", unfinished)
	}
}

func TestTheFirstClearingWaitsToBeAllowed(t *testing.T) {
	w := newClearingWorld(t)
	w.message("old", 9, "10-0")
	c := w.clearing()
	if done, err := c.once(context.Background()); done || err != nil {
		t.Fatal(done, err)
	}
	if events, _, files, _ := w.left(); len(events) != 1 || len(files) != 1 || !c.toldWaits {
		t.Fatal(events, files, c.toldWaits)
	}
	w.allow()
	if done, err := c.once(context.Background()); !done || err != nil {
		t.Fatal(done, err)
	}
	if events, _, files, _ := w.left(); len(events)+len(files) != 0 {
		t.Fatal(events, files)
	}
}

func TestANewInstallationClearsByItself(t *testing.T) {
	w := newClearingWorld(t)
	c := w.clearing()
	w.message("old", 9, "10-0")
	if done, err := c.once(context.Background()); !done || err != nil {
		t.Fatal(done, err)
	}
	if events, _, files, _ := w.left(); len(events)+len(files) != 0 || !c.isAllowed() {
		t.Fatal(events, files)
	}
}

func TestWhileTheQueueIsAwayNothingGoes(t *testing.T) {
	w := newClearingWorld(t)
	w.message("old", 9, "10-0")
	w.allow()
	w.queue.away = errors.New("away")
	if done, err := w.clearing().once(context.Background()); done || err == nil {
		t.Fatal(done, err)
	}
	if events, _, files, _ := w.left(); len(events) != 1 || len(files) != 1 {
		t.Fatal(events, files)
	}
}

func TestWhatArrivesWhileTheJournalIsShortenedStays(t *testing.T) {
	w := newClearingWorld(t)
	w.message("old", 9, "")
	_, ends, _, err := w.journal.Lines()
	if err != nil {
		t.Fatal(err)
	}
	w.message("meanwhile", 0, "")
	if err := w.journal.Without(map[int]bool{0: true}, ends); err != nil {
		t.Fatal(err)
	}
	w.message("after", 0, "")
	again, _ := OpenJournal(w.journal.path, 0)
	w.journal = again
	events, _, _, _ := w.left()
	same(t, "events", events, []string{"after", "meanwhile"})
}

func TestAJournalThatHoldsInMemoryIsNotShortened(t *testing.T) {
	w := newClearingWorld(t)
	w.message("old", 9, "10-0")
	_, ends, _, _ := w.journal.Lines()
	w.journal.held = append(w.journal.held, json.RawMessage(`{}`))
	if err := w.journal.Without(map[int]bool{0: true}, ends); err == nil {
		t.Fatal("what waits in memory would be written twice")
	}
	if _, _, upto, _ := w.journal.Lines(); upto != -1 {
		t.Fatal("it is read as if it were whole")
	}
}

func TestACopyThatDoesNotBecomeTheJournalLeavesNothing(t *testing.T) {
	sync, free := syncFile, freeOn
	fail := func(*os.File) error { return errors.New("made up") }
	for fault, breaks := range map[string]func(w *clearingWorld){
		"no room":     func(*clearingWorld) { freeOn = func(string) (int64, error) { return leftFree - 1, nil } },
		"in the copy": func(*clearingWorld) { syncFile = fail },
		"in its last part": func(*clearingWorld) {
			syncFile = func(f *os.File) error { syncFile = fail; return f.Sync() }
		},
		"held meanwhile": func(w *clearingWorld) {
			syncFile = func(f *os.File) error { w.journal.unwritable = true; return f.Sync() }
		},
	} {
		t.Run(fault, func(t *testing.T) {
			defer func() { syncFile, freeOn = sync, free }()
			w := newClearingWorld(t)
			w.message("old", 9, "10-0")
			w.allow()
			before, _ := os.ReadFile(w.journal.path)
			breaks(w)
			if done, err := w.clearing().once(context.Background()); done || err == nil {
				t.Fatal(done, err)
			}
			if after, _ := os.ReadFile(w.journal.path); string(after) != string(before) {
				t.Error("the journal changed")
			}
			if _, err := os.Stat(w.journal.shorter()); err == nil {
				t.Error("the copy is still there")
			}
			if entries, _ := os.ReadDir(w.custody.dir); len(entries) != 0 {
				t.Error("on a full disk the files make the room")
			}
		})
	}
}

func TestACopyThatAStopLeftGoesAtTheStart(t *testing.T) {
	w := newClearingWorld(t)
	if err := os.WriteFile(w.journal.shorter(), []byte("half"), 0o600); err != nil {
		t.Fatal(err)
	}
	w.clearing()
	if _, err := os.Stat(w.journal.shorter()); err == nil {
		t.Fatal("it is still there")
	}
}

func TestALeaveTakenBackIsNotGivenAgainByAStart(t *testing.T) {
	w := newClearingWorld(t)
	c := w.clearing()
	if done, err := c.once(context.Background()); !done || err != nil {
		t.Fatal(done, err)
	}
	if err := os.Remove(c.allowed); err != nil {
		t.Fatal(err)
	}
	again := w.clearing()
	if done, err := again.once(context.Background()); done || err != nil || again.isAllowed() {
		t.Fatal(done, err)
	}
}

func TestFilesGoWhereTheJournalIsEmpty(t *testing.T) {
	w := newClearingWorld(t)
	w.file("what-nora-sent", 9)
	w.allow()
	if done, err := w.clearing().once(context.Background()); !done || err != nil {
		t.Fatal(done, err)
	}
	if _, _, files, _ := w.left(); len(files) != 0 {
		t.Fatal(files)
	}
}

func TestAFileThatComesAgainStays(t *testing.T) {
	w := newClearingWorld(t)
	w.file("again", 9)
	w.file("too-new-to-go", 1)
	w.allow()
	spare, err := w.custody.spare(nil, w.ago(7))
	if err != nil || len(spare) != 2 {
		t.Fatal(spare, err)
	}
	if _, err := w.custody.Put("again", strings.NewReader("generated"), "image/jpeg", "", ""); err != nil {
		t.Fatal(err)
	}
	for _, file := range spare {
		if err := w.custody.release(file, w.ago(7)); err != nil {
			t.Fatal(err)
		}
	}
	_, _, files, _ := w.left()
	same(t, "files", files, []string{"again", "too-new-to-go"})
}

// followedQueue takes everything, and has finished with everything.
type followedQueue struct{ clearingQueue }

func (q *followedQueue) EnsureGroup(context.Context) error { return nil }
func (q *followedQueue) Enqueue(_ context.Context, _ []byte, _, eventID string) (string, string, error) {
	return "10-0", eventID, nil
}

func TestTheBridgeClearsWhileItRuns(t *testing.T) {
	was := firstLook
	firstLook = time.Millisecond
	defer func() { firstLook = was }()
	w := newClearingWorld(t)
	w.message("old", 9, "10-0")
	w.allow()
	s := NewSink(SinkConfig{AccountKey: "acct", Key: testKey, KeyVersion: 1, Journal: w.journal,
		Queue: &followedQueue{clearingQueue{given: "50-0"}}, Custody: w.custody, Metrics: NewMetrics()})
	ctx, stop := context.WithCancel(context.Background())
	if err := s.Start(ctx); err != nil {
		t.Fatal(err)
	}
	for until := time.Now().Add(10 * time.Second); time.Now().Before(until); time.Sleep(5 * time.Millisecond) {
		if entries, _ := os.ReadDir(w.custody.dir); len(entries) == 0 {
			break
		}
	}
	stop()
	<-s.done
	if events, _, files, _ := w.left(); len(events)+len(files) != 0 {
		t.Fatal(events, files)
	}
}

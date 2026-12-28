package bridge

// What this bridge captured goes seven days after it came in, once Nora has finished with it. The rule is that of nora/platform/bridge/clearing.py, from the same cases.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const (
	keptFor      = 7 * 24 * time.Hour
	clearedEvery = 24 * time.Hour
	lookEvery    = 10 * time.Minute
	// clearingAllowed lies beside the journal. Whoever runs Nora makes it to allow the first clearing
	// of what is there.
	clearingAllowed = "clearing-allowed"
	// clearingBegun it makes itself once it was allowed. A leave that somebody took back is not given
	// again at the next start, even where the bridge holds nothing.
	clearingBegun = "clearing-begun"
)

// firstLook leaves the hand-over after a start its time.
var firstLook = time.Minute

// follower is a queue that tells what Nora has finished with.
type follower interface {
	Reached(ctx context.Context) (given string, waiting map[string]bool, err error)
}

// clearing takes out of the journal and the folder what is no longer needed. Nothing waits for it,
// and whatever goes wrong in it only leaves things where they are.
type clearing struct {
	journal *Journal
	queue   follower
	custody *Custody
	now     func() time.Time
	allowed string
	begun   string
	// fresh is asked before anything is captured: a new installation holds nothing anybody could miss.
	fresh                                bool
	toldWaits, toldFault, toldUnfinished bool
}

func newClearing(j *Journal, q follower, c *Custody) *clearing {
	cl := &clearing{journal: j, queue: q, custody: c, now: time.Now,
		allowed: filepath.Join(filepath.Dir(j.path), clearingAllowed),
		begun:   filepath.Join(filepath.Dir(j.path), clearingBegun)}
	j.dropLeftover()
	_, err := os.Stat(cl.begun)
	cl.fresh = !cl.isAllowed() && err != nil && cl.holdsNothing()
	return cl
}

func (c *clearing) isAllowed() bool {
	_, err := os.Stat(c.allowed)
	return err == nil
}

func (c *clearing) holdsNothing() bool {
	records, _, err := c.journal.Recover()
	files, err2 := os.ReadDir(c.custody.dir)
	if err != nil || err2 != nil || len(files) > 0 {
		return false
	}
	for _, raw := range records {
		if readLine(raw).Envelope != nil {
			return false
		}
	}
	return true
}

func (c *clearing) run(ctx context.Context) {
	var cleared time.Time
	for wait := firstLook; ; wait = lookEvery {
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		if c.now().Sub(cleared) < clearedEvery || (c.toldWaits && !c.isAllowed()) {
			continue
		}
		done, err := c.once(ctx)
		if err != nil && !c.toldFault {
			slog.Warn("nothing is cleared for now; it is tried again", "error", errClass(err),
				"no_room", errors.Is(err, errNoRoom))
		}
		c.toldFault = err != nil
		if done {
			cleared = c.now()
		}
	}
}

// once clears, or says what a first clearing would take; false when it is still to be done.
func (c *clearing) once(ctx context.Context) (done bool, err error) {
	if c.fresh {
		if err := os.WriteFile(c.allowed, nil, 0o600); err != nil {
			return false, err
		}
		c.fresh = false
	}
	limit := c.now().Add(-keptFor)
	given, waiting, err := c.queue.Reached(ctx)
	if err != nil {
		return false, err
	}
	records, ends, upto, err := c.journal.Lines()
	if err != nil || upto < 0 {
		return false, err
	}
	gone, kept, unfinished := sortLines(records, given, waiting, limit.UnixMilli())
	if unfinished > 0 && !c.toldUnfinished {
		slog.Warn("arrivals older than seven days stay, with their files: Nora is not known to have finished with them",
			"arrivals", unfinished)
	}
	c.toldUnfinished = unfinished > 0
	spare, err := c.custody.spare(kept, limit)
	if err != nil {
		return false, err
	}
	var size int64
	for _, file := range spare {
		size += file.size
	}
	if !c.isAllowed() {
		if !c.toldWaits {
			slog.Warn("the first clearing waits to be allowed: this is what it would take, older than seven days",
				"journal_lines", len(gone), "files", len(spare), "bytes", size)
		}
		c.toldWaits = true
		return false, nil
	}
	// The files first: on a full disk they make the room that a copy of the journal needs.
	for _, file := range spare {
		if err := c.custody.release(file, limit); err != nil {
			return false, err
		}
	}
	if err := os.WriteFile(c.begun, nil, 0o600); err != nil {
		return false, err
	}
	if len(gone) > 0 {
		if err := c.journal.Without(gone, ends); err != nil {
			return false, err
		}
	}
	if len(gone)+len(spare) > 0 {
		slog.Info("cleared what is older than seven days", "journal_lines", len(gone), "files", len(spare), "bytes", size)
	}
	return true, nil
}

type journalLineOf struct {
	Type     string    `json:"type"`
	Envelope *Envelope `json:"envelope"`
	EventID  string    `json:"event_id"`
	StreamID string    `json:"stream_id"`
}

func readLine(raw json.RawMessage) (line journalLineOf) {
	_ = json.Unmarshal(raw, &line) // a line that says nothing has only its age
	return line
}

// sortLines says which lines go, whose events stay, and how many stay only because Nora has not
// finished with them.
func sortLines(records []json.RawMessage, given string, waiting map[string]bool, limitMS int64) (gone map[int]bool, kept map[string]bool, unfinished int) {
	lines := make([]journalLineOf, len(records))
	entries := map[string]string{}
	for i, raw := range records {
		lines[i] = readLine(raw)
		if lines[i].Type == recEnqueued {
			entries[lines[i].EventID] = lines[i].StreamID
		}
	}
	gone, kept = map[int]bool{}, map[string]bool{}
	seen := map[string]bool{}
	var at int64 // a line without a time of its own is as old as the one before it
	for i, line := range lines {
		if line.Envelope != nil && line.Envelope.ReceivedMS > 0 {
			at = line.Envelope.ReceivedMS
		}
		old := at < limitMS
		switch {
		case line.Type == recEvent && line.Envelope != nil:
			id := line.Envelope.EventID
			goes := old && isFinished(entries[id], given, waiting)
			if old && !goes {
				unfinished++
			}
			seen[id] = true
			gone[i], kept[id] = goes, !goes
		case seen[line.EventID]:
			gone[i] = !kept[line.EventID]
		default:
			gone[i] = old
		}
		if !gone[i] {
			delete(gone, i)
		}
	}
	for id, stays := range kept {
		if !stays {
			delete(kept, id)
		}
	}
	return gone, kept, unfinished
}

// isFinished says whether Nora has finished with a queue entry: it was given to her, and she keeps it
// no longer as waiting.
func isFinished(entry, given string, waiting map[string]bool) bool {
	at, nth, err := entryPlace(entry)
	lastAt, lastNth, err2 := entryPlace(given)
	if err != nil || err2 != nil || waiting[entry] {
		return false
	}
	return at < lastAt || (at == lastAt && nth <= lastNth)
}

func entryPlace(entry string) (at, nth uint64, err error) {
	first, second, _ := strings.Cut(entry, "-")
	if at, err = strconv.ParseUint(first, 10, 64); err != nil {
		return 0, 0, fmt.Errorf("not an entry: %w", err)
	}
	if second != "" {
		nth, err = strconv.ParseUint(second, 10, 64)
	}
	return at, nth, err
}

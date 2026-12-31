package bridge

// What this bridge captured goes seven days after it came in, once Nora has finished with it. The rule is that of nora/platform/bridge/clearing.py, from the same cases.

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"os"
	"path/filepath"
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

// unfinishedReader tells which arrivals of this account Nora has not finished recording.
type unfinishedReader interface {
	UnfinishedSources(ctx context.Context) (map[string]bool, error)
}

// clearing takes out of the journal and the folder what is no longer needed. Nothing waits for it,
// and whatever goes wrong in it only leaves things where they are.
type clearing struct {
	journal  *Journal
	store    unfinishedReader
	custody  *Custody
	setAside func() ([]*Envelope, error)
	now      func() time.Time
	allowed  string
	begun    string
	// fresh is asked before anything is captured: a new installation holds nothing anybody could miss.
	fresh                                bool
	toldWaits, toldFault, toldUnfinished bool
}

func newClearing(j *Journal, store unfinishedReader, c *Custody, setAside func() ([]*Envelope, error)) *clearing {
	if setAside == nil {
		setAside = func() ([]*Envelope, error) { return nil, nil }
	}
	cl := &clearing{journal: j, store: store, custody: c, setAside: setAside, now: time.Now,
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
	records, ends, upto, err := c.journal.Lines()
	if err != nil || upto < 0 {
		return false, err
	}
	asideEnvs, err := c.setAside()
	if err != nil {
		return false, err
	}
	var unfinished map[string]bool
	if c.store != nil {
		unfinished, err = c.store.UnfinishedSources(ctx)
		if err != nil {
			return false, err
		}
	}
	gone, kept, pending := sortLines(records, unfinished, limit.UnixMilli(), asideEnvs)
	if pending > 0 && !c.toldUnfinished {
		slog.Warn("arrivals older than seven days stay, with their files: Nora is not known to have finished with them",
			"arrivals", pending)
	}
	c.toldUnfinished = pending > 0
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
// finished with them. `unfinished` is the set of unfinished `source_digest`s from Postgres, or nil
// when it cannot be told.
func sortLines(records []json.RawMessage, unfinished map[string]bool, limitMS int64, setAside []*Envelope) (gone map[int]bool, kept map[string]bool, pending int) {
	lines := make([]journalLineOf, len(records))
	handed := map[string]bool{}
	asideIDs := map[string]bool{}
	for i, raw := range records {
		lines[i] = readLine(raw)
		switch lines[i].Type {
		case recEnqueued:
			if lines[i].StreamID == "intake" {
				handed[lines[i].EventID] = true
			}
		case recSetAside:
			asideIDs[lines[i].EventID] = true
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
			finished := asideIDs[id] || (handed[id] && unfinished != nil && !unfinished[CanonicalDigest(line.Envelope.SourceKey)])
			goes := old && finished
			if old && !goes {
				pending++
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
	for _, env := range setAside {
		if env != nil && env.EventID != "" {
			kept[env.EventID] = true
		}
	}
	return gone, kept, pending
}

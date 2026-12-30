package bridge

// The capture journal: one file of `<len> <crc32> <json>\n` records, fsynced after every append, on
// the bridge's own volume. By the rules of nora/platform/bridge/journal.py: nothing is written behind
// half a line, damage in the middle is never read past, and a full journal refuses, never drops.

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"hash/crc32"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
)

// JournalError is durable capture being broken: refused appends (capacity,
// fsync failure) and unrecoverable interior corruption both land here so a
// caller can tell "stop upstream" from "try again".
type JournalError struct{ msg string }

func (e *JournalError) Error() string { return e.msg }

func journalErrorf(format string, args ...any) *JournalError {
	return &JournalError{msg: fmt.Sprintf(format, args...)}
}

// DefaultMaxBytes bounds the journal. The contract calls intake-down
// buffering bounded; 512 MiB of ~2 KB envelopes is ~250k events of runway.
const DefaultMaxBytes int64 = 512 << 20

// mostHeld is how many records wait in memory at most; beyond that one is refused.
const mostHeld = 10_000

// Journal is the one owner of its file: it alone knows where the next line goes, and brings the end
// in order before it writes one. What Keep cannot write waits in memory and is written first.
type Journal struct {
	path     string
	maxBytes int64

	mu         sync.Mutex
	end        int64 // where the last whole line ends, -1 until the file was looked at
	held       []json.RawMessage
	unwritable bool // the last write failed
}

// OpenJournal names the file. It is looked at before the first write, not here.
func OpenJournal(path string, maxBytes int64) (*Journal, error) {
	if path == "" {
		return nil, errors.New("the journal has no path")
	}
	if maxBytes <= 0 {
		maxBytes = DefaultMaxBytes
	}
	return &Journal{path: path, maxBytes: maxBytes, end: -1}, nil
}

// Probe proves that writing works, before upstream starts and to see whether it is mended. What was
// held is on disk after it. The probe itself is taken back out: it is a test, not data.
func (j *Journal) Probe() error {
	j.mu.Lock()
	defer j.mu.Unlock()
	probe := json.RawMessage(`{"type":"probe"}`)
	if err := j.writeLocked(probe); err != nil {
		return err
	}
	end := j.end - int64(len(journalLine(probe)))
	if err := os.Truncate(j.path, end); err != nil {
		j.unwritable = true
		return journalErrorf("journal probe rollback failed: %v", err)
	}
	j.end = end
	return nil
}

func journalLine(rec json.RawMessage) string {
	return fmt.Sprintf("%d %08x %s\n", len(rec), crc32.ChecksumIEEE(rec), rec)
}

// Append writes one record durably, or fails and leaves nothing of it.
func (j *Journal) Append(rec json.RawMessage) error {
	j.mu.Lock()
	defer j.mu.Unlock()
	return j.writeLocked(rec)
}

// Keep is Append, but one that cannot be written waits in memory: held says so. It fails only when
// memory is full too.
func (j *Journal) Keep(rec json.RawMessage) (held bool, err error) {
	j.mu.Lock()
	defer j.mu.Unlock()
	if err = j.writeLocked(rec); err == nil {
		return false, nil
	}
	if len(j.held) >= mostHeld {
		return false, err
	}
	j.held = append(j.held, bytes.Clone(rec))
	return true, nil
}

// writeLocked writes all that is held and then rec, at the end of the last whole line.
func (j *Journal) writeLocked(rec json.RawMessage) (err error) {
	defer func() { j.unwritable = err != nil }()
	var lines strings.Builder
	for _, one := range j.held {
		lines.WriteString(journalLine(one))
	}
	lines.WriteString(journalLine(rec))
	f, err := os.OpenFile(j.path, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
	if err != nil {
		return journalErrorf("journal open failed: %v", err)
	}
	defer f.Close()
	if err := j.settleLocked(f); err != nil {
		return err
	}
	end := j.end + int64(lines.Len())
	if end > j.maxBytes {
		return journalErrorf("journal capacity reached (%d > %d bytes)", end, j.maxBytes)
	}
	if _, err := f.WriteString(lines.String()); err != nil {
		return journalErrorf("journal append failed: %v", err)
	}
	if err := syncFile(f); err != nil {
		return journalErrorf("journal fsync failed: %v", err)
	}
	j.end, j.held = end, nil
	return nil
}

// syncFile is what a test puts a failing disk in place of.
var syncFile = (*os.File).Sync

// settleLocked takes away what a crash or a failed write left behind the last whole line, for a line
// written behind it would make it damage in the middle.
func (j *Journal) settleLocked(f *os.File) error {
	st, err := f.Stat()
	if err != nil {
		return journalErrorf("journal stat failed: %v", err)
	}
	if size := st.Size(); j.end < 0 || size < j.end || (size > j.end && !j.unwritable) {
		data, err := os.ReadFile(j.path)
		if err != nil {
			return journalErrorf("journal read failed: %v", err)
		}
		_, j.end, _ = wholeLines(data)
	}
	if st.Size() > j.end {
		if err := f.Truncate(j.end); err != nil {
			return journalErrorf("journal truncate failed: %v", err)
		}
	}
	return nil
}

// Recover reads every record in order, those held in memory last, and says whether a torn last line
// was left out. It changes nothing: the next write takes that line away. Damage with a line after it
// is a JournalError, for reading past it would silently lose or reorder later records.
func (j *Journal) Recover() (records []json.RawMessage, torn bool, err error) {
	j.mu.Lock()
	defer j.mu.Unlock()
	data, err := os.ReadFile(j.path)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, false, journalErrorf("journal read failed: %v", err)
	}
	if j.unwritable && j.end >= 0 && int64(len(data)) > j.end {
		data = data[:j.end] // a write that failed is no record, however whole it looks
	}
	records, end, damage := wholeLines(data)
	if damage >= 0 {
		return nil, false, journalErrorf("journal interior corruption at byte %d", damage)
	}
	return append(records, j.held...), end < int64(len(data)), nil
}

// Lines reads the first `upto` bytes, which end with a whole line: the records and where each ends.
// `upto` is -1 while the journal is broken, holds a line in memory or was never looked at.
func (j *Journal) Lines() (records []json.RawMessage, ends []int64, upto int64, err error) {
	if upto = j.settled(); upto <= 0 {
		return nil, nil, upto, nil
	}
	data := make([]byte, upto)
	f, err := os.Open(j.path)
	if err != nil {
		return nil, nil, 0, journalErrorf("journal read failed: %v", err)
	}
	defer f.Close()
	if _, err := io.ReadFull(f, data); err != nil {
		return nil, nil, 0, journalErrorf("journal read failed: %v", err)
	}
	records, end, damage := wholeLines(data)
	if damage >= 0 || end != upto {
		return nil, nil, 0, journalErrorf("journal is not whole; nothing is taken out of it")
	}
	at := int64(0)
	for {
		n := bytes.IndexByte(data[at:], '\n')
		if n < 0 {
			return records, ends, upto, nil
		}
		at += int64(n) + 1
		ends = append(ends, at)
	}
}

func (j *Journal) settled() int64 {
	j.mu.Lock()
	defer j.mu.Unlock()
	if j.unwritable || len(j.held) > 0 {
		return -1
	}
	return j.end
}

// leftFree is what a copy of the journal has to leave free on its disk, for what arrives meanwhile.
const leftFree int64 = 16 << 20

var errNoRoom = journalErrorf("the disk has no room for a copy of the journal")

// freeOn is what a test puts a full disk in place of.
var freeOn = func(dir string) (int64, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(dir, &st); err != nil {
		return 0, err
	}
	return int64(st.Bavail) * int64(st.Bsize), nil
}

func (j *Journal) shorter() string { return j.path + ".shorter" }

// dropLeftover takes away a copy that did not become the journal, also one that a stop in the middle
// left.
func (j *Journal) dropLeftover() { _ = os.Remove(j.shorter()) }

// Without takes the lines at the places `gone` out of those Lines gave. The copy is made beside the
// others' work; only what was added meanwhile and the change of names hold them up. It fails, and
// leaves the journal as it was, unless all that stays is on disk.
func (j *Journal) Without(gone map[int]bool, ends []int64) (err error) {
	upto := ends[len(ends)-1]
	old, err := os.Open(j.path)
	if err != nil {
		return journalErrorf("journal not shortened: %v", err)
	}
	defer old.Close()
	size, start := int64(0), int64(0)
	for i, end := range ends {
		if !gone[i] {
			size += end - start
		}
		start = end
	}
	if free, err := freeOn(filepath.Dir(j.path)); err != nil || free < size+leftFree {
		return errNoRoom
	}
	// It may fill the disk; where it became the journal there is none.
	defer j.dropLeftover()
	shorter, err := os.OpenFile(j.shorter(), os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return journalErrorf("journal not shortened: %v", err)
	}
	defer shorter.Close()
	start = 0
	for i, end := range ends {
		if !gone[i] {
			if _, err := io.Copy(shorter, io.NewSectionReader(old, start, end-start)); err != nil {
				return journalErrorf("journal not shortened: %v", err)
			}
		}
		start = end
	}
	if err := syncFile(shorter); err != nil {
		return journalErrorf("journal not shortened: %v", err)
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	st, err := os.Stat(j.path)
	if err != nil || j.unwritable || len(j.held) > 0 || j.end < upto || st.Size() != j.end {
		return journalErrorf("journal changed otherwise than by new lines; it stays")
	}
	if _, err := io.Copy(shorter, io.NewSectionReader(old, upto, j.end-upto)); err != nil {
		return journalErrorf("journal not shortened: %v", err)
	}
	if err := syncFile(shorter); err != nil {
		return journalErrorf("journal not shortened: %v", err)
	}
	now, err := shorter.Stat()
	if err != nil {
		return journalErrorf("journal not shortened: %v", err)
	}
	if err := os.Rename(shorter.Name(), j.path); err != nil {
		return journalErrorf("journal not shortened: %v", err)
	}
	j.end = now.Size()
	if dir, err := os.Open(filepath.Dir(j.path)); err == nil {
		_ = dir.Sync()
		dir.Close()
	}
	return nil
}

// wholeLines gives the records, where the last whole line ends, and where damage begins that has a
// line after it, -1 without any. Only a last line can be torn: a crash interrupts the last append.
func wholeLines(data []byte) (records []json.RawMessage, end, damage int64) {
	damage = -1
	for {
		n := bytes.IndexByte(data[end:], '\n')
		if n < 0 {
			return records, end, damage
		}
		next := end + int64(n) + 1
		if rec, ok := parseRecord(string(data[end : next-1])); ok {
			records = append(records, rec)
		} else if next >= int64(len(data)) {
			return records, end, damage
		} else if damage < 0 {
			damage = end
		}
		end = next
	}
}

// parseRecord validates "<len> <crc32> <json>" and returns the payload.
func parseRecord(line string) (json.RawMessage, bool) {
	sp := strings.IndexByte(line, ' ')
	if sp <= 0 {
		return nil, false
	}
	wantLen, err := strconv.Atoi(line[:sp])
	if err != nil {
		return nil, false
	}
	rest := line[sp+1:]
	sp = strings.IndexByte(rest, ' ')
	if sp != 8 {
		return nil, false
	}
	crc, err := strconv.ParseUint(rest[:sp], 16, 32)
	if err != nil {
		return nil, false
	}
	payload := rest[sp+1:]
	if len(payload) != wantLen || crc32.ChecksumIEEE([]byte(payload)) != uint32(crc) {
		return nil, false
	}
	var js any
	if err := json.Unmarshal([]byte(payload), &js); err != nil {
		return nil, false
	}
	return json.RawMessage(payload), true
}

package bridge

// Low-cardinality counters for the durable path, matching the contract's
// vocabulary (captured / enqueued / duplicate_suppressed /
// delivery_confirmed / receipt outcomes / capture_halted / custody). No
// labels on event or room ids — a platform id in a metric label is the same
// disclosure as in a log line, so there are none.

import (
	"fmt"
	"sort"
	"strings"
	"sync"
	"sync/atomic"

	"instagram-bridge/internal/domain"
)

// Metrics is a tiny counter registry exposed at GET /metrics.
type Metrics struct {
	mu       sync.RWMutex // a series is made the first time it is counted
	counters map[string]*atomic.Int64
}

func NewMetrics() *Metrics {
	m := &Metrics{counters: map[string]*atomic.Int64{}}
	for _, name := range []string{
		"captured", "capture_error", "capture_halted",
		"admission_denied", "transition_replay_suppressed",
		"duplicate_suppressed", "ambiguous_retained",
		"enqueued", "enqueue_retry", "drainer_backlog_drop",
		"custody_spooled", "custody_fetch_failed",
		"receipt_sent", "receipt_failed",
		"action_executed", "action_replayed", "action_conflicted",
		"action_confirmed", "action_rejected", "action_uncertain", "action_unsupported",
	} {
		m.counters[name] = &atomic.Int64{}
	}
	for _, reason := range unknownReasons {
		m.counters[accessUnknownDrops(reason)] = &atomic.Int64{}
	}
	// Every one exists from the start, so a zero reads as zero and a read
	// handler never writes the map.
	for _, of := range []string{"tags_post", "tags_reel", "tags_story_frame", "mentions_story_frame"} {
		for _, state := range domain.TagStates {
			m.counters["item_"+of+"_"+string(state)] = &atomic.Int64{}
		}
	}
	return m
}

// accessUnknownDrops is one series of the counter every bridge shares.
func accessUnknownDrops(reason string) string {
	return `access_unknown_drops_total{platform="instagram",reason="` + reason + `"}`
}

// Count adds one to a counter (unknown names are created so a new metric
// can never panic on first use).
func (m *Metrics) Count(name string) {
	m.mu.RLock()
	c, ok := m.counters[name]
	m.mu.RUnlock()
	if !ok {
		m.mu.Lock()
		if c, ok = m.counters[name]; !ok {
			c = &atomic.Int64{}
			m.counters[name] = c
		}
		m.mu.Unlock()
	}
	c.Add(1)
}

// APIRead and APIOperation count what the door of Nora's API answered, in the
// series every server of hers has. Each word is one of a closed set.
func (m *Metrics) APIRead(contract, collection, outcome string) {
	m.Count(fmt.Sprintf("nora_api_reads_total{contract=%q,collection=%q,outcome=%q}",
		contract, collection, outcome))
}

func (m *Metrics) APIOperation(contract, kind, outcome string) {
	m.Count(fmt.Sprintf("nora_api_operations_total{contract=%q,kind=%q,outcome=%q}",
		contract, kind, outcome))
}

// Value is the counter's current value (for tests).
func (m *Metrics) Value(name string) int64 {
	m.mu.RLock()
	defer m.mu.RUnlock()
	if c, ok := m.counters[name]; ok {
		return c.Load()
	}
	return 0
}

// Render is the Prometheus text exposition: each counter of the bridge's own
// under nora_bridge_, and the shared ones under their own name.
func (m *Metrics) Render() string {
	m.mu.RLock()
	defer m.mu.RUnlock()
	names := make([]string, 0, len(m.counters))
	for n := range m.counters {
		names = append(names, n)
	}
	sort.Strings(names)
	var b strings.Builder
	for _, n := range names {
		full := n
		if !strings.HasPrefix(n, "nora_") {
			full = "nora_bridge_" + n
		}
		fmt.Fprintf(&b, "%s %d\n", full, m.counters[n].Load())
	}
	return b.String()
}

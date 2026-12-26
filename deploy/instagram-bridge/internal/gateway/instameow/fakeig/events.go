package fakeig

import (
	"encoding/json"
	"sync"
)

// Events is where a test's gateway emits what arrived: it keeps each event, in order.
type Events struct {
	mu   sync.Mutex
	kept []any
}

// Emit implements the gateway's EventSink.
func (e *Events) Emit(event any) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.kept = append(e.kept, event)
}

// All is every event so far, as it was emitted.
func (e *Events) All() []any {
	e.mu.Lock()
	defer e.mu.Unlock()
	return append([]any(nil), e.kept...)
}

// Decoded is every event so far, as its JSON reads.
func (e *Events) Decoded() []map[string]any {
	all := e.All()
	out := make([]map[string]any, len(all))
	for i, event := range all {
		raw, err := json.Marshal(event)
		if err != nil {
			panic(err)
		}
		if err := json.Unmarshal(raw, &out[i]); err != nil {
			panic(err)
		}
	}
	return out
}

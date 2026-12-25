package observability

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

func TestPollingDoesNotHideBusinessTraces(t *testing.T) {
	previous := otel.GetTracerProvider()
	recorder := tracetest.NewSpanRecorder()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder)))
	t.Cleanup(func() { otel.SetTracerProvider(previous) })
	handler := TraceHTTP(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))
	for _, path := range []string{"/health", "/live", "/ready", "/metrics", "/v1/system/health"} {
		handler.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, path, nil))
	}
	if got := len(recorder.Ended()); got != 0 {
		t.Fatalf("polling exported %d spans", got)
	}
	asked := httptest.NewRequest(http.MethodPost, "/v1/platform/operations", nil)
	asked.Header.Set("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01")
	handler.ServeHTTP(httptest.NewRecorder(), asked)
	handler.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodGet, "/accounts/1", nil))
	if got := len(recorder.Ended()); got != 2 {
		t.Fatalf("two business requests exported %d spans", got)
	}
}

// A log line inside a span carries that span's ids, which is the join between
// a trace in Jaeger and the container's log.
func TestALogLineCarriesItsTraceID(t *testing.T) {
	prev := otel.GetTracerProvider()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(tracetest.NewSpanRecorder())))
	t.Cleanup(func() { otel.SetTracerProvider(prev) })

	var buf bytes.Buffer
	logger := slog.New(logHandler(&buf, slog.LevelInfo))

	ctx, span := Tracer().Start(context.Background(), "unit")
	logger.WarnContext(ctx, "something happened", "room", "1183780976338188")
	span.End()

	var line map[string]any
	if err := json.Unmarshal(buf.Bytes(), &line); err != nil {
		t.Fatalf("log line is not JSON: %v (%s)", err, buf.String())
	}
	if line["trace_id"] != span.SpanContext().TraceID().String() {
		t.Errorf("trace_id = %v, want %s", line["trace_id"], span.SpanContext().TraceID())
	}
	if line["span_id"] != span.SpanContext().SpanID().String() {
		t.Errorf("span_id = %v, want %s", line["span_id"], span.SpanContext().SpanID())
	}
}

// Our lines and the library's are one record: the names, the level's spelling
// and a UTC time with milliseconds.
func TestOursAndTheLibrarysLinesAreOneRecord(t *testing.T) {
	SetupLogging(false)
	var ours, library bytes.Buffer
	slog.New(logHandler(&ours, slog.LevelInfo)).Error("said")
	log := LibraryLog(&library, false)
	log.Error().Msg("said")
	for _, written := range []*bytes.Buffer{&ours, &library} {
		var line map[string]any
		if err := json.Unmarshal(written.Bytes(), &line); err != nil {
			t.Fatalf("log line is not JSON: %v (%s)", err, written.String())
		}
		at, _ := line["timestamp"].(string)
		if _, err := time.Parse("2006-01-02T15:04:05.000Z", at); err != nil {
			t.Errorf("timestamp %q is not RFC 3339 UTC with milliseconds", at)
		}
		if line["level"] != "ERROR" || line["severity_number"] != 17.0 ||
			line["message"] != "said" || line["service.name"] != ServiceName {
			t.Errorf("not the record: %s", written.String())
		}
	}
	if got := levelName(slog.LevelWarn.String()); got != "WARNING" {
		t.Errorf("a warning is spelled %q", got)
	}
}

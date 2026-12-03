package observability_test

import (
	"bufio"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/observability"

	"github.com/jackc/pgx/v5/pgproto3"
	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
	logspb "go.opentelemetry.io/proto/otlp/collector/logs/v1"
	metricspb "go.opentelemetry.io/proto/otlp/collector/metrics/v1"
	tracespb "go.opentelemetry.io/proto/otlp/collector/trace/v1"
	resourcepb "go.opentelemetry.io/proto/otlp/resource/v1"
	"google.golang.org/protobuf/proto"
)

func TestIdentifierLogFieldEscapesLineBreaks(t *testing.T) {
	field := observability.ConversationID("123\r\n456").LogAttr()
	if field.Key != observability.ConversationIDKey || field.Value.String() != "123\\r\\n456" {
		t.Fatalf("unexpected identifier field: %v", field)
	}
}

func TestSetupExportsAllSignalsAndCorrelatesLogs(t *testing.T) {
	var mu sync.Mutex
	bodies := map[string][]byte{}
	sink := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(r.Body)
		if err != nil {
			t.Errorf("read OTLP body: %v", err)
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		mu.Lock()
		bodies[r.URL.Path] = body
		mu.Unlock()
	}))
	t.Cleanup(sink.Close)

	t.Setenv("OTEL_SDK_DISABLED", "false")
	t.Setenv("OTEL_SERVICE_NAME", "bridge-otel-test")
	t.Setenv("OTEL_RESOURCE_ATTRIBUTES", "service.namespace=nora,service.version=1.2.3")
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", sink.URL)
	t.Setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
	for _, signal := range []string{"TRACES", "LOGS", "METRICS"} {
		t.Setenv("OTEL_"+signal+"_EXPORTER", "otlp")
		for _, suffix := range []string{"_ENDPOINT", "_PROTOCOL", "_COMPRESSION", "_HEADERS"} {
			t.Setenv("OTEL_EXPORTER_OTLP_"+signal+suffix, "")
		}
	}
	t.Setenv("OTEL_EXPORTER_OTLP_COMPRESSION", "")
	t.Setenv("OTEL_EXPORTER_OTLP_HEADERS", "")

	oldLogger := slog.Default()
	oldTP, oldMP, oldProp := otel.GetTracerProvider(), otel.GetMeterProvider(), otel.GetTextMapPropagator()
	t.Cleanup(func() {
		slog.SetDefault(oldLogger)
		otel.SetTracerProvider(oldTP)
		otel.SetMeterProvider(oldMP)
		otel.SetTextMapPropagator(oldProp)
	})
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	shutdown, err := observability.Setup(ctx, false)
	if err != nil {
		t.Fatal(err)
	}
	logCtx, span := otel.Tracer("test").Start(ctx, "bridge test")
	slog.WarnContext(logCtx, "bridge test warning")
	span.End()
	if err := shutdown(ctx); err != nil {
		t.Fatal(err)
	}

	mu.Lock()
	defer mu.Unlock()
	var traces tracespb.ExportTraceServiceRequest
	var logs logspb.ExportLogsServiceRequest
	var metrics metricspb.ExportMetricsServiceRequest
	for path, msg := range map[string]proto.Message{
		"/v1/traces": &traces, "/v1/logs": &logs, "/v1/metrics": &metrics,
	} {
		if len(bodies[path]) == 0 {
			t.Fatalf("no export to %s", path)
		}
		if err := proto.Unmarshal(bodies[path], msg); err != nil {
			t.Fatalf("decode %s: %v", path, err)
		}
	}
	record := logs.GetResourceLogs()[0].GetScopeLogs()[0].GetLogRecords()[0]
	if hex.EncodeToString(record.GetTraceId()) != span.SpanContext().TraceID().String() ||
		hex.EncodeToString(record.GetSpanId()) != span.SpanContext().SpanID().String() {
		t.Fatalf("log carries trace %x and span %x, want %v", record.GetTraceId(), record.GetSpanId(), span.SpanContext())
	}
	if record.GetBody().GetStringValue() != "bridge test warning" || record.GetSeverityText() != "WARN" {
		t.Fatalf("unexpected OTLP log: %v", record)
	}
	for _, attrs := range [][]string{
		resourceNames(traces.GetResourceSpans()[0].GetResource()),
		resourceNames(logs.GetResourceLogs()[0].GetResource()),
		resourceNames(metrics.GetResourceMetrics()[0].GetResource()),
	} {
		if strings.Join(attrs, "/") != "bridge-otel-test/nora/1.2.3" {
			t.Errorf("service resource = %v", attrs)
		}
	}
}

func resourceNames(resource *resourcepb.Resource) []string {
	attrs := map[string]string{}
	for _, attr := range resource.GetAttributes() {
		attrs[attr.GetKey()] = attr.GetValue().GetStringValue()
	}
	return []string{attrs["service.name"], attrs["service.namespace"], attrs["service.version"]}
}

func TestSessionStateGauge(t *testing.T) {
	for _, tc := range []struct {
		want string
		opts gateway.Options
	}{
		{"connected", gateway.Options{State: domain.StateAuthenticated, Connected: true}},
		{"disconnected", gateway.Options{State: domain.StateAuthenticated}},
		{"logged_out", gateway.Options{State: domain.StateLoggedOut}},
		{"unavailable", gateway.Options{}},
	} {
		t.Run(tc.want, func(t *testing.T) {
			reader := sdkmetric.NewManualReader()
			mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
			previous := otel.GetMeterProvider()
			otel.SetMeterProvider(mp)
			t.Cleanup(func() {
				otel.SetMeterProvider(previous)
				_ = mp.Shutdown(context.Background())
			})
			gateway.NewBridge(tc.opts)
			var data metricdata.ResourceMetrics
			if err := reader.Collect(context.Background(), &data); err != nil {
				t.Fatal(err)
			}
			seen := map[string]int64{}
			for _, scope := range data.ScopeMetrics {
				for _, instrument := range scope.Metrics {
					if instrument.Name != "nora.bridge.session.state" {
						continue
					}
					for _, point := range instrument.Data.(metricdata.Gauge[int64]).DataPoints {
						state, _ := point.Attributes.Value("state")
						platform, _ := point.Attributes.Value("nora.platform")
						if platform.AsString() != "instagram" {
							t.Errorf("platform = %q", platform)
						}
						seen[state.AsString()] = point.Value
					}
				}
			}
			if len(seen) != 4 || seen[tc.want] != 1 {
				t.Fatalf("session gauge = %v, want four series with %s active", seen, tc.want)
			}
			for _, state := range []string{"connected", "disconnected", "logged_out", "unavailable"} {
				if value, ok := seen[state]; !ok || (state != tc.want && value != 0) {
					t.Errorf("inactive series %s = %d (present %t)", state, value, ok)
				}
			}
		})
	}
}

func TestNoTraceparentToInstagram(t *testing.T) {
	target := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		for _, header := range []string{"traceparent", "tracestate", "baggage"} {
			if r.Header.Get(header) != "" {
				t.Errorf("Instagram CDN received %s", header)
			}
		}
		_, _ = io.WriteString(w, "cdn object")
	}))
	t.Cleanup(target.Close)
	client := bridge.NewFetchClient()
	transport := client.Transport.(*http.Transport)
	roots := x509.NewCertPool()
	roots.AddCert(target.Certificate())
	transport.TLSClientConfig = &tls.Config{RootCAs: roots, ServerName: "example.com"}
	transport.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
		if addr != "cdninstagram.com:443" {
			return nil, fmt.Errorf("unexpected CDN address: %s", addr)
		}
		return (&net.Dialer{}).DialContext(ctx, network, target.Listener.Addr().String())
	}
	custody, err := bridge.NewCustody(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	tp := sdktrace.NewTracerProvider()
	ctx, span := tp.Tracer("test").Start(context.Background(), "capture")
	defer span.End()
	previous := otel.GetTextMapPropagator()
	otel.SetTextMapPropagator(propagation.TraceContext{})
	t.Cleanup(func() { otel.SetTextMapPropagator(previous) })
	rec, err := custody.FetchURL(ctx, client, "https://cdninstagram.com/object", "key", "")
	if err != nil || rec.Size != int64(len("cdn object")) {
		t.Fatalf("CDN fetch = %v, %v", rec, err)
	}
}

func TestRedisAndPgSpansAreChildrenOfTheRequest(t *testing.T) {
	recorder := tracetest.NewSpanRecorder()
	tp := sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))
	prev := otel.GetTracerProvider()
	otel.SetTracerProvider(tp)
	t.Cleanup(func() { otel.SetTracerProvider(prev) })

	redisAddr := protocolServer(t, redisPing)
	pgAddr := protocolServer(t, pgEmptyAction)
	queue, err := bridge.NewQueue("redis://"+redisAddr, "instagram", "acct", "worker")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = queue.Close() })
	store, err := bridge.NewActionStore(context.Background(),
		"postgres://test@"+pgAddr+"/test?sslmode=disable&default_query_exec_mode=simple_protocol", "instagram", "acct")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(store.Close)

	handler := otelhttp.NewHandler(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if err := queue.Ping(r.Context()); err != nil {
			t.Error(err)
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		if row, err := store.Get(r.Context(), "test-action"); err != nil || row != nil {
			t.Errorf("empty action read = %v, %v", row, err)
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		w.WriteHeader(http.StatusNoContent)
	}), "request")
	response := httptest.NewRecorder()
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	handler.ServeHTTP(response, httptest.NewRequestWithContext(ctx, http.MethodGet, "/", nil))
	if response.Code != http.StatusNoContent {
		t.Fatalf("request status = %d", response.Code)
	}
	checkClientParents(t, recorder.Ended())
}

func checkClientParents(t *testing.T, spans []sdktrace.ReadOnlySpan) {
	t.Helper()
	var request trace.SpanContext
	for _, span := range spans {
		if span.SpanKind() == trace.SpanKindServer {
			request = span.SpanContext()
		}
	}
	if !request.IsValid() {
		t.Fatal("no request span")
	}
	var redis, pg bool
	for _, span := range spans {
		if span.SpanKind() != trace.SpanKindClient || span.Parent().SpanID() != request.SpanID() ||
			span.SpanContext().TraceID() != request.TraceID() {
			continue
		}
		for _, attr := range span.Attributes() {
			switch {
			case attr.Key == "db.system" && attr.Value.AsString() == "redis" && span.Name() == "ping":
				redis = true
			case attr.Key == "db.system.name" && attr.Value.AsString() == "postgresql" &&
				strings.HasPrefix(span.Name(), "query"):
				pg = true
			}
			if strings.Contains(attr.Value.Emit(), "test-action") {
				t.Errorf("span %s exposed SQL parameters in %s", span.Name(), attr.Key)
			}
		}
	}
	if !redis || !pg {
		var children []string
		for _, span := range spans {
			children = append(children, span.Name())
		}
		t.Fatalf("request's Redis ping child=%t, Postgres query child=%t, spans=%v", redis, pg, children)
	}
}

func protocolServer(t *testing.T, handle func(net.Conn) error) string {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		conn, err := ln.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		_ = conn.SetDeadline(time.Now().Add(3 * time.Second))
		if err := handle(conn); err != nil {
			t.Errorf("test datastore: %v", err)
		}
	}()
	t.Cleanup(func() {
		_ = ln.Close()
		<-done
	})
	return ln.Addr().String()
}

func redisPing(conn net.Conn) error {
	reader := bufio.NewReader(conn)
	for {
		var n int
		if _, err := fmt.Fscanf(reader, "*%d\r\n", &n); err != nil {
			return err
		}
		args := make([]string, n)
		for i := range args {
			var length int
			if _, err := fmt.Fscanf(reader, "$%d\r\n", &length); err != nil {
				return err
			}
			arg := make([]byte, length+2)
			if _, err := io.ReadFull(reader, arg); err != nil {
				return err
			}
			args[i] = string(arg[:length])
		}
		var reply string
		switch args[0] {
		case "hello":
			reply = "%0\r\n"
		case "client":
			reply = "+OK\r\n"
		case "ping":
			_, err := io.WriteString(conn, "+PONG\r\n")
			return err
		default:
			return fmt.Errorf("unexpected Redis command %q", args[0])
		}
		if _, err := io.WriteString(conn, reply); err != nil {
			return err
		}
	}
}

func pgEmptyAction(conn net.Conn) error {
	pg := pgproto3.NewBackend(conn, conn)
	startup, err := pg.ReceiveStartupMessage()
	if err != nil {
		return err
	}
	if _, ok := startup.(*pgproto3.StartupMessage); !ok {
		return fmt.Errorf("expected Postgres startup, got %T", startup)
	}
	pg.Send(&pgproto3.AuthenticationOk{})
	pg.Send(&pgproto3.ParameterStatus{Name: "standard_conforming_strings", Value: "on"})
	pg.Send(&pgproto3.ParameterStatus{Name: "client_encoding", Value: "UTF8"})
	pg.Send(&pgproto3.ReadyForQuery{TxStatus: 'I'})
	if err := pg.Flush(); err != nil {
		return err
	}
	msg, err := pg.Receive()
	if err != nil {
		return err
	}
	query, ok := msg.(*pgproto3.Query)
	if !ok || !strings.Contains(query.String, "FROM bridge_action") {
		return fmt.Errorf("unexpected Postgres message %v", msg)
	}
	pg.Send(&pgproto3.CommandComplete{CommandTag: []byte("SELECT 0")})
	pg.Send(&pgproto3.ReadyForQuery{TxStatus: 'I'})
	return pg.Flush()
}

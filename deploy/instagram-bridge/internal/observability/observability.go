// Package observability installs the bridge's OpenTelemetry SDK.
package observability

import (
	"context"
	"errors"
	"log/slog"
	"os"
	"strings"

	"go.opentelemetry.io/contrib/bridges/otelslog"
	"go.opentelemetry.io/contrib/exporters/autoexport"
	"go.opentelemetry.io/contrib/instrumentation/runtime"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/propagation"
	sdklog "go.opentelemetry.io/otel/sdk/log"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// Setup configures the three SDK signals and returns their shutdown function.
func Setup(ctx context.Context, verbose bool) (func(context.Context) error, error) {
	level := slog.LevelInfo
	if verbose {
		level = slog.LevelDebug
	}
	stdout := slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{
		Level: level,
		ReplaceAttr: func(_ []string, attr slog.Attr) slog.Attr {
			// The collector hashes these on the OTLP path. Omit them from stdout.
			switch attr.Key {
			case "gen_ai.conversation.id", "instagram.fbid", "user.id", "user.name":
				return slog.Attr{}
			default:
				return attr
			}
		},
	})
	slog.SetDefault(slog.New(stdout))
	if strings.EqualFold(os.Getenv("OTEL_SDK_DISABLED"), "true") {
		return func(context.Context) error { return nil }, nil
	}

	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(
		propagation.TraceContext{}, propagation.Baggage{},
	))
	res, err := resource.New(ctx,
		resource.WithAttributes(attribute.String("service.name", "instagram-bridge")),
		resource.WithFromEnv(),
		resource.WithTelemetrySDK(),
	)
	if err != nil {
		return nil, err
	}
	spans, traceErr := autoexport.NewSpanExporter(ctx)
	logs, logErr := autoexport.NewLogExporter(ctx)
	reader, metricErr := autoexport.NewMetricReader(ctx)

	var shutdowns []func(context.Context) error
	if traceErr == nil {
		tp := sdktrace.NewTracerProvider(sdktrace.WithBatcher(spans), sdktrace.WithResource(res), sdktrace.WithSampler(sdktrace.AlwaysSample()))
		otel.SetTracerProvider(tp)
		shutdowns = append(shutdowns, tp.Shutdown)
	}
	if logErr == nil {
		lp := sdklog.NewLoggerProvider(sdklog.WithProcessor(sdklog.NewBatchProcessor(logs)), sdklog.WithResource(res))
		slog.SetDefault(slog.New(slog.NewMultiHandler(stdout,
			otelslog.NewHandler("instagram-bridge", otelslog.WithLoggerProvider(lp)))))
		shutdowns = append(shutdowns, lp.Shutdown)
	}
	if metricErr == nil {
		mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader), sdkmetric.WithResource(res))
		otel.SetMeterProvider(mp)
		shutdowns = append(shutdowns, mp.Shutdown)
		metricErr = runtime.Start(runtime.WithMeterProvider(mp))
	}
	return func(ctx context.Context) error {
		var err error
		for _, shutdown := range shutdowns {
			err = errors.Join(err, shutdown(ctx))
		}
		return err
	}, errors.Join(traceErr, logErr, metricErr)
}

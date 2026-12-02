package instameow

import (
	"context"
	"errors"

	"instagram-bridge/internal/domain"

	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
)

func (b *Bridge) recordDisconnect(ctx context.Context) {
	b.disconnects.Add(ctx, 1, metric.WithAttributes(
		attribute.String("nora.platform", "instagram"),
		attribute.String("reason", "unknown"),
	))
}

func (b *Bridge) registerSessionMetrics() {
	meter := otel.Meter("instagram-bridge")
	b.disconnects, _ = meter.Int64Counter("nora.bridge.session.disconnects")
	_, _ = meter.Int64ObservableGauge("nora.bridge.session.state", metric.WithInt64Callback(
		func(_ context.Context, observer metric.Int64Observer) error {
			current := b.measuredSessionState()
			for _, state := range [...]string{"connected", "disconnected", "logged_out", "unavailable"} {
				var value int64
				if state == current {
					value = 1
				}
				observer.Observe(value, metric.WithAttributes(attribute.String("nora.platform", "instagram"), attribute.String("state", state)))
			}
			return nil
		}))
}

func (b *Bridge) measuredSessionState() string {
	b.mu.RLock()
	defer b.mu.RUnlock()
	switch {
	case b.unavailable:
		return "unavailable"
	case b.state == domain.StateLoggedOut:
		return "logged_out"
	case b.state == domain.StateAuthenticated && b.connected:
		return "connected"
	default:
		return "disconnected"
	}
}

func knownSessionRejection(err error) bool {
	return needsHuman(err) || errors.Is(err, httpclient.ErrAccountSuspended) ||
		errors.Is(err, httpclient.ErrTokenInvalidated)
}

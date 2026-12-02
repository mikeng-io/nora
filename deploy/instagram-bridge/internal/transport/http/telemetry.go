package httptransport

import (
	"net/http"
	"strings"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"
)

func traceHTTP(h http.Handler) http.Handler {
	return otelhttp.NewHandler(h, "instagram-bridge",
		otelhttp.WithFilter(func(r *http.Request) bool {
			switch r.URL.Path {
			case "/health", "/v1/health", "/v1/self", "/events":
				return false
			default:
				return true
			}
		}),
	)
}

// route adds the `http.route` attribute, which otelhttp does not set on a
// server span. It runs inside the mux because the route is only known once the
// mux has matched. It does NOT rename the span: otelhttp does that after the
// handler returns and would overwrite any name set here.
func route(pattern string, h http.HandlerFunc) http.HandlerFunc {
	path := pattern
	if _, rest, ok := strings.Cut(pattern, " "); ok {
		path = rest
	}
	return func(w http.ResponseWriter, r *http.Request) {
		trace.SpanFromContext(r.Context()).SetAttributes(attribute.String("http.route", path))
		h(w, r)
	}
}

// patternOnlyRoute is route for a path whose variable segment must not be
// recorded. otelhttp puts the RAW path into `url.path` when it opens the
// server span, and sets nothing path-shaped afterwards, so overwriting it here
// with the pattern leaves the span carrying `/posts/{shortcode}` and never
// the shortcode. (An igid in `url.path` is allowed, docs/design/platform/instagram.md «Observation»; a post's
// shortcode is not, which is why this is not simply Route.)
func patternOnlyRoute(pattern string, h http.HandlerFunc) http.HandlerFunc {
	path := pattern
	if _, rest, ok := strings.Cut(pattern, " "); ok {
		path = rest
	}
	return func(w http.ResponseWriter, r *http.Request) {
		trace.SpanFromContext(r.Context()).SetAttributes(
			attribute.String("http.route", path),
			attribute.String("url.path", path),
		)
		h(w, r)
	}
}

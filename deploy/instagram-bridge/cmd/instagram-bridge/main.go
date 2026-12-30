// Nora's Instagram transport, on the private network only (deploy/instagram-bridge/README.md).
//
//	instagram-bridge --port 18082 --session /session
package main

// The composition root: flags, logging, tracing, and wiring. Every behaviour
// lives in internal/ (docs/design/platform/instagram.md).

// A challenge of Instagram's is a normal state, not a crash: the bridge stays ready and its health
// says what the session is. Nothing here exits non-zero for a captcha, because a routine event would
// then look like a dead container.

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"sync"
	"syscall"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/observability"
	"instagram-bridge/internal/session"
	httptransport "instagram-bridge/internal/transport/http"
)

// stopWithin is the most the whole end may take, whatever hangs: Docker kills the container 10 s
// after it asked.
var stopWithin = 8 * time.Second

func main() { os.Exit(run(os.Args[1:], nil)) }

// How often a bridge without an account key looks for a credential it must not use.
var credentialCheck = 5 * time.Second

// standIn puts a session of a test's own in place of Instagram's: options for the gateway, and
// what is told once the bridge listens. Nil in production, where the supervisor builds the session.
type standIn struct {
	options func(*gateway.Options)
	started func(bridgeParts)
}

// run is the whole program, and returns its exit code.
func run(args []string, instead *standIn) int {
	flags := flag.NewFlagSet("instagram-bridge", flag.ExitOnError)
	var (
		port       = flags.Int("port", envInt("NORA_BRIDGE_PORT", envInt("IG_BRIDGE_PORT", 18082)), "HTTP port (private nora network only)")
		sessionDir = flags.String("session", envStr("IG_SESSION_DIR", "/session"), "directory holding cookies + reconnection state")
		verbose    = flags.Bool("v", false, "log the protocol client's own output")
		// The bearer of the social addresses. Nora's API knows its callers apart.
		token = envStr("NORA_BRIDGE_API_TOKEN", envStr("NORA_BRIDGE_TOKEN", ""))
		// The social write bridge's own bearer. Unset, the /social routes are served to nobody.
		writeToken = envStr("NORA_INSTAGRAM_WRITE_TOKEN", "")
	)
	_ = flags.Parse(args) // it exits on an error
	observability.SetupLogging(*verbose)

	log.SetFlags(log.LstdFlags | log.LUTC)
	log.SetPrefix("[bridge] ")

	if err := os.MkdirAll(*sessionDir, 0o700); err != nil {
		slog.Error("cannot create session dir", "dir", *sessionDir, "error", err)
		return 2
	}

	callers, err := httptransport.CallersFromEnv(os.Getenv)
	if err == nil {
		err = callers.NoneIs(map[string]string{
			"NORA_BRIDGE_API_TOKEN": os.Getenv("NORA_BRIDGE_API_TOKEN"),
			"NORA_BRIDGE_TOKEN":     os.Getenv("NORA_BRIDGE_TOKEN"), "NORA_INSTAGRAM_WRITE_TOKEN": writeToken})
	}
	if err != nil {
		slog.Error("the callers' settings are refused", "error", err)
		return 2
	}
	if token == "" {
		slog.Error("NORA_BRIDGE_TOKEN is not set: the social addresses answer nobody")
	}
	store := session.Store{Dir: *sessionDir}
	// Never empty once a credential is there: what is received would go to a stream nobody reads.
	// Without one nothing is received, so the bridge may wait without the key. "default" is a key
	// like any other: it is what Nora reads where her settings name none.
	accountKey := envStr("NORA_BRIDGE_ACCOUNT_KEY", "")
	intakeURL := envStr("NORA_BRIDGE_INTAKE_URL", "")
	intakeCred := envStr("NORA_BRIDGE_INTAKE_CREDENTIAL", "")
	hasCred := store.HasCredential()
	noAccountKey := accountKey == ""
	noIntake := intakeURL == "" || intakeCred == ""
	if noAccountKey && hasCred {
		slog.Error("NORA_BRIDGE_ACCOUNT_KEY is not set and a credential is here; refusing to start")
		return 2
	}
	if noIntake && hasCred {
		slog.Error("NORA_BRIDGE_INTAKE_URL and NORA_BRIDGE_INTAKE_CREDENTIAL are required with a credential; refusing to start")
		return 2
	}
	self, _ := store.LoadSelf()
	commentPolicy, problems := commentPolicyFromEnv(os.Getenv)
	for _, p := range problems {
		slog.Error("comment writes disabled: invalid configuration", "problem", p)
	}
	slog.Info("comment writes", "enabled", commentPolicy.WritesEnabled,
		"daily_cap", commentPolicy.DailyCap, "min_interval", commentPolicy.MinInterval.String())
	if writeToken != "" && writeToken == token {
		slog.Error("social writes disabled: NORA_INSTAGRAM_WRITE_TOKEN must differ from the shared bridge token")
	}
	slog.Info("social writes", "enabled", writeToken != "" && writeToken != token)
	docs, docProblems := queryDocsFromEnv(os.Getenv)
	for _, p := range docProblems {
		slog.Error("graphql read disabled: invalid configuration", "problem", p)
	}
	// Whether each is set, never the value: an operator reading this line
	// learns which read will answer 501.
	slog.Info("graphql documents", "story_configured", docs.Story != "",
		"timeline_configured", docs.Timeline != "")
	d, err := durableFromEnv(
		envStr("NORA_BRIDGE_JOURNAL", ""),
		intakeURL,
		intakeCred,
		hasCred,
		envStr("DATABASE_URL", ""),
		envStr("NORA_BRIDGE_PROJECTION_DIR", "/bridge-projection"),
		accountKey,
		envStr("NORA_BRIDGE_CORRELATION_KEY", ""),
		envInt("NORA_BRIDGE_CORRELATION_KEY_VERSION", 1),
	)
	if err != nil {
		slog.Error("durable bridge wiring failed", "error", err)
		return 2
	}
	options := gateway.Options{
		Store:  store,
		State:  domain.StateLoggedOut,
		Detail: app.DetailStarting,
		Self:   self,
		Docs:   docs,
	}
	if instead != nil {
		instead.options(&options)
	}
	parts := wire(options, time.Now(), commentPolicy, d, callers)
	gw := parts.gateway
	if why := parts.part.NotReady(); why != "" {
		slog.Error("not ready; what arrives is captured all the same", "reason", why)
	}

	libLog := observability.LibraryLog(os.Stdout, *verbose)

	asked, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	// It receives until the acts under way have ended, for they need its session.
	ctx, stopReceiving := context.WithCancel(context.Background())
	defer stopReceiving()

	shutdownTracing, err := observability.SetupTracing(ctx)
	if err != nil {
		// Tracing is observability, not function: a bridge that cannot export
		// spans still serves messages. Logged loudly and carried on without it.
		slog.Error("tracing setup failed; continuing untraced", "error", err)
		shutdownTracing = func(context.Context) error { return nil }
	}

	srv := httptransport.NewServer(fmt.Sprintf(":%d", *port), parts.handler(token, writeToken))

	var wg sync.WaitGroup
	// DURABLE CAPTURE PREFLIGHT, BEFORE UPSTREAM RECEIVE: probe the journal, recover its records and
	// replay pending enqueues. Only when that succeeds, now or later, may the socket open.
	d.projection.Poll(ctx)
	wg.Add(1)
	go func() {
		defer wg.Done()
		tick := time.NewTicker(2 * time.Second)
		defer tick.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
				d.projection.Poll(ctx)
			}
		}
	}()
	if err := parts.sink.Start(ctx); err != nil {
		// Not fatal to the process: the gate stays shut until the journal is mended, and the health
		// says so. Reads and operations keep serving.
		slog.Error("durable capture preflight failed; upstream receive stays closed", "error", err)
		wg.Add(1)
		go func() {
			defer wg.Done()
			for err != nil {
				select {
				case <-ctx.Done():
					return
				case <-time.After(bridge.JournalRetry):
					err = parts.sink.Start(ctx)
				}
			}
			slog.Info("the journal is mended; upstream receive may open")
		}()
	}
	// The supervisor runs even with no credential on disk. It is what READS
	// the session directory, so starting it unconditionally is what lets an
	// operator drop a `Copy as cURL` paste into the volume and have the bridge
	// pick it up within a backoff cycle, instead of needing a restart to
	// discover a file that is already there.
	if instead == nil {
		wg.Add(1)
		go func() {
			defer wg.Done()
			// Missing account key or intake: given a credential now it ends, and its next start says why.
			if !noAccountKey && !noIntake {
				gw.Supervise(ctx, libLog)
				return
			}
			for !store.HasCredential() {
				select {
				case <-ctx.Done():
					return
				case <-time.After(credentialCheck):
				}
			}
			stop()
		}()
	} else {
		instead.started(parts)
	}

	go func() {
		slog.Info("listening", "port", *port, "session_dir", *sessionDir)
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			slog.Error("http server failed", "error", err)
			stop()
		}
	}()

	<-asked.Done()
	stop() // a second signal ends it at once
	slog.Info("shutting down")
	defer time.AfterFunc(stopWithin, func() {
		slog.Error("the end hangs; leaving without it")
		os.Exit(1)
	}).Stop()
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = srv.Shutdown(shutdownCtx)
	stopReceiving()
	gw.Shutdown()
	wg.Wait()
	flushCtx, cancelFlush := context.WithTimeout(context.Background(), time.Second)
	defer cancelFlush()
	_ = shutdownTracing(flushCtx)
	return 0
}

func envStr(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

func envInt(name string, fallback int) int {
	if v := os.Getenv(name); v != "" {
		if n, err := strconv.Atoi(v); err == nil {
			return n
		}
	}
	return fallback
}

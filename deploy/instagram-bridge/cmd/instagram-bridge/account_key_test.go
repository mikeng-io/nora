package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// What compose hands a bridge: the infrastructure's settings, and the account key as given.
func given(t *testing.T, accountKey string) (session string) {
	t.Setenv("NORA_BRIDGE_JOURNAL", filepath.Join(t.TempDir(), "journal.jsonl"))
	t.Setenv("NORA_REDIS_URL", "redis://127.0.0.1:1/0")
	t.Setenv("NORA_BRIDGE_CORRELATION_KEY", strings.Repeat("00", 32))
	t.Setenv("NORA_BRIDGE_PROJECTION_DIR", t.TempDir())
	t.Setenv("NORA_BRIDGE_ACCOUNT_KEY", accountKey)
	t.Setenv("DATABASE_URL", "")
	return t.TempDir()
}

func paste(t *testing.T, session string) {
	if err := os.WriteFile(filepath.Join(session, "cookies.curl"), []byte("curl x"), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestACredentialWithoutAnAccountKeyIsRefused(t *testing.T) {
	for _, key := range []string{"", "default"} {
		session := given(t, key)
		paste(t, session)
		if code := run([]string{"--port", "0", "--session", session}, nil); code != 2 {
			t.Errorf("account key %q beside a credential ran (exit %d)", key, code)
		}
	}
}

func TestWithoutACredentialItWaitsForNoKeyAndEndsWhenOneIsGiven(t *testing.T) {
	credentialCheck = 10 * time.Millisecond
	t.Cleanup(func() { credentialCheck = 5 * time.Second })
	session := given(t, "")
	ended := make(chan int, 1)
	go func() { ended <- run([]string{"--port", "0", "--session", session}, nil) }()

	select {
	case code := <-ended:
		t.Fatalf("a bridge that is not set up ended (exit %d)", code)
	case <-time.After(300 * time.Millisecond):
	}
	paste(t, session)

	select {
	case <-ended:
	case <-time.After(10 * time.Second):
		t.Fatal("it went on with a credential and no account key")
	}
}

package main

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// What compose hands a bridge: the infrastructure's settings, and the account key as given.
func given(t *testing.T, accountKey string) (session string) {
	t.Setenv("NORA_BRIDGE_JOURNAL", filepath.Join(t.TempDir(), "journal.jsonl"))
	t.Setenv("NORA_BRIDGE_INTAKE_URL", "http://127.0.0.1:1")
	t.Setenv("NORA_BRIDGE_INTAKE_CREDENTIAL", "nora_service_"+strings.Repeat("b", 43))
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
	session := given(t, "")
	paste(t, session)
	if code := run([]string{"--port", "0", "--session", session}, nil); code != 2 {
		t.Errorf("no account key beside a credential ran (exit %d)", code)
	}
}

func TestACredentialWithoutIntakeCredentialIsRefused(t *testing.T) {
	session := given(t, "default")
	t.Setenv("NORA_BRIDGE_INTAKE_CREDENTIAL", "")
	paste(t, session)
	if code := run([]string{"--port", "0", "--session", session}, nil); code != 2 {
		t.Errorf("no intake credential beside a credential ran (exit %d)", code)
	}
}

func TestWithoutACredentialItWaitsWithBlankIntakeCredentialAndEndsWhenOneIsGiven(t *testing.T) {
	credentialCheck = 10 * time.Millisecond
	t.Cleanup(func() { credentialCheck = 5 * time.Second })
	session := given(t, "")
	t.Setenv("NORA_BRIDGE_INTAKE_CREDENTIAL", "")
	ended := make(chan int, 1)
	go func() { ended <- run([]string{"--port", "0", "--session", session}, nil) }()

	select {
	case code := <-ended:
		t.Fatalf("a bridge that is not set up ended with blank intake cred (exit %d)", code)
	case <-time.After(300 * time.Millisecond):
	}
	paste(t, session)

	select {
	case <-ended:
	case <-time.After(10 * time.Second):
		t.Fatal("it went on with a credential and blank intake credential")
	}
}

// Nora reads the stream named "default" where her settings name none.
func TestTheKeyDefaultRunsWithACredential(t *testing.T) {
	session := given(t, "default")
	paste(t, session)
	ended := make(chan int, 1)
	go func() { ended <- run([]string{"--port", "0", "--session", session}, nil) }()

	select {
	case code := <-ended:
		t.Fatalf("it did not run (exit %d)", code)
	case <-time.After(500 * time.Millisecond):
	}
	if err := syscall.Kill(os.Getpid(), syscall.SIGTERM); err != nil { // as compose stops it
		t.Fatal(err)
	}
	<-ended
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

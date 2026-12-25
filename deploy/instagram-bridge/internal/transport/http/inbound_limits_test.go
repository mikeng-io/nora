package httptransport

// The inbound limits that are about TIME and NUMBER: how long one request body
// may take to arrive and how many bodies are read at once. They run over a real socket, because a recorder can neither stall nor be cut
// off, and a limit that is never exercised is a limit that is not there.

import (
	"bufio"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
)

// listen serves the real routes on an ephemeral port.
func listen(t *testing.T) *httptest.Server {
	t.Helper()
	ts := httptest.NewServer(New(app.New(fakeSession{authenticated}, failingPorts{}, failingPorts{}), bridge.NewMetrics(), time.Now()).Routes())
	t.Cleanup(ts.Close)
	return ts
}

// setDuration swaps a package limit for one test and restores it afterwards.
func setDuration(t *testing.T, p *time.Duration, v time.Duration) {
	t.Helper()
	prev := *p
	*p = v
	t.Cleanup(func() { *p = prev })
}

// A client that declares a body and then stops sending it holds a goroutine and
// a body slot for as long as it likes, unless the body has a deadline. The
// deadline answers 400: what arrived is not a request.
func TestAStalledRequestBodyIsCutOff(t *testing.T) {
	setDuration(t, &bodyReadTimeout, 150*time.Millisecond)
	ts := listen(t)
	conn, err := net.Dial("tcp", strings.TrimPrefix(ts.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fmt.Fprintf(conn, "POST /posts/%s/comments HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{\"text\":", testCode)
	_ = conn.SetReadDeadline(time.Now().Add(3 * time.Second))
	reply, err := bufio.NewReader(conn).ReadString('\n')
	if err != nil || !strings.Contains(reply, " 400 ") {
		t.Fatalf("reply %q (err %v); want a 400 once the body deadline has passed", reply, err)
	}
}

// Each body read holds a slot. A full set of slots answers 503 at once, with
// the envelope's `unavailable`, and the request is retryable: it goes through
// as soon as a slot is free.
func TestTheBodyReadersAreBounded(t *testing.T) {
	for i := 0; i < maxBodyReaders; i++ {
		bodySlots <- struct{}{}
	}
	t.Cleanup(func() {
		for len(bodySlots) > 0 {
			<-bodySlots
		}
	})
	h := handler(authenticated, nil)
	rec := do(h, http.MethodPost, "/posts/"+testCode+"/comments", `{"text":"hi"}`)
	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("with every slot held, status = %d, want 503 (%s)", rec.Code, rec.Body.String())
	}
	if said := bodyOf(t, rec)["error"].(map[string]any)["code"]; said != "unavailable" {
		t.Fatalf("code = %v, want unavailable", said)
	}
	for len(bodySlots) > 0 {
		<-bodySlots
	}
	if rec := do(h, http.MethodPost, "/posts/"+testCode+"/comments", `{"text":"hi"}`); rec.Code == http.StatusServiceUnavailable {
		t.Fatalf("with the slots free, status is still 503")
	}
}

// A refused request's body is not waited on. With every slot held, a POST that
// declares a body and never sends it still gets its 503 at once, on a connection
// that is then closed, so refused requests cannot hold readers.
func TestARefusedRequestIsAnsweredWithoutWaitingForItsBody(t *testing.T) {
	for i := 0; i < maxBodyReaders; i++ {
		bodySlots <- struct{}{}
	}
	t.Cleanup(func() {
		for len(bodySlots) > 0 {
			<-bodySlots
		}
	})
	ts := listen(t)
	conn, err := net.Dial("tcp", strings.TrimPrefix(ts.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	_, err = fmt.Fprintf(conn, "POST /posts/%s/comments HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n", testCode)
	if err != nil {
		t.Fatal(err)
	}
	_ = conn.SetReadDeadline(time.Now().Add(1 * time.Second))
	resp, err := http.ReadResponse(bufio.NewReader(conn), nil)
	if err != nil {
		t.Fatalf("no answer to a refused request within a second (waiting for its body?): %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("status = %d, want 503", resp.StatusCode)
	}
	if !resp.Close {
		t.Fatalf("the connection of a refused request was kept open")
	}
}

// serve runs h on the server the bridge has, at an address of its own.
func serve(t *testing.T, h http.HandlerFunc) string {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := NewServer("", h)
	go func() { _ = server.Serve(listener) }()
	t.Cleanup(func() { _ = server.Close() })
	return listener.Addr().String()
}

// closesWithin says whether the server ends the connection after `sent`, whatever it answers.
func closesWithin(t *testing.T, address, sent string, within time.Duration) bool {
	t.Helper()
	conn, err := net.Dial("tcp", address)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	if _, err := fmt.Fprint(conn, sent); err != nil {
		t.Fatal(err)
	}
	_ = conn.SetReadDeadline(time.Now().Add(within))
	_, err = io.Copy(io.Discard, conn)
	return err == nil
}

// A connection that asks for nothing more, or whose body nobody reads and never comes, is ended.
func TestNoConnectionStaysOpenForNothing(t *testing.T) {
	setDuration(t, &refusedBodyDrain, 100*time.Millisecond)
	setDuration(t, &idleTimeout, 100*time.Millisecond)
	address := serve(t, func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusUnauthorized) })
	for name, sent := range map[string]string{
		"idle":              "GET / HTTP/1.1\r\nHost: x\r\n\r\n",
		"a body never sent": "POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n",
	} {
		if !closesWithin(t, address, sent, 2*time.Second) {
			t.Errorf("%s: the connection is still open", name)
		}
	}
}

// What a request asks for may take longer than any of these limits, with a body and without one.
func TestALongAnswerIsNotCutOff(t *testing.T) {
	setDuration(t, &refusedBodyDrain, 100*time.Millisecond)
	setDuration(t, &idleTimeout, 100*time.Millisecond)
	address := serve(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			if _, status := readBody(w, r, 100, 200*time.Millisecond); status != http.StatusOK {
				t.Errorf("the body is refused: %d", status)
			}
		}
		select {
		case <-r.Context().Done():
			t.Errorf("%s was cut off", r.Method)
		case <-time.After(500 * time.Millisecond):
		}
	})
	for _, method := range []string{http.MethodGet, http.MethodPost} {
		var body io.Reader
		if method == http.MethodPost {
			body = strings.NewReader("a body")
		}
		request, _ := http.NewRequest(method, "http://"+address, body)
		answer, err := http.DefaultClient.Do(request)
		if err != nil {
			t.Fatalf("%s: %v", method, err)
		}
		_ = answer.Body.Close()
	}
}

// A body that is read may take longer to arrive than one nobody reads.
func TestALongUploadIsNotCutOff(t *testing.T) {
	setDuration(t, &refusedBodyDrain, 100*time.Millisecond)
	address := serve(t, func(w http.ResponseWriter, r *http.Request) {
		if raw, status := readBody(w, r, 100, 5*time.Second); status != http.StatusOK || len(raw) != 6 {
			t.Errorf("an upload of 600 ms: %d, %d bytes", status, len(raw))
		}
	})
	reader, writer := io.Pipe()
	go func() {
		for range 6 {
			_, _ = writer.Write([]byte("x"))
			time.Sleep(100 * time.Millisecond)
		}
		_ = writer.Close()
	}()
	answer, err := http.Post("http://"+address, "text/plain", reader)
	if err != nil {
		t.Fatal(err)
	}
	_ = answer.Body.Close()
}

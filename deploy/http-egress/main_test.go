package main

import (
	"bufio"
	"bytes"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"
)

func TestRejectClientOnwardProxyAndPorts(t *testing.T) {
	h := handler()
	for _, target := range []string{"http://example.invalid:22/", "http://example.invalid/"} {
		r := httptest.NewRequest(http.MethodGet, target, nil)
		if target == "http://example.invalid/" {
			r.Header.Set("X-Upstream-Https-Proxy", "http://user:secret@127.0.0.1:80")
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != http.StatusForbidden {
			t.Fatalf("expected policy refusal, got %d", w.Code)
		}
	}
}

// The page scraper has no other way out, so what this lets through it can reach.
func TestRefusesPrivateDestinations(t *testing.T) {
	server := httptest.NewServer(handler())
	defer server.Close()
	for _, host := range []string{"127.0.0.1", "10.77.0.2", "172.17.0.1", "192.168.1.1", "100.64.0.2",
		"169.254.169.254", "[::1]", "[fd00:77::2]", "[::ffff:10.77.0.2]"} {
		for _, asked := range []string{"GET http://" + host + "/", "CONNECT " + host + ":443"} {
			c, err := net.Dial("tcp", server.Listener.Addr().String())
			if err != nil {
				t.Fatal(err)
			}
			fmt.Fprintf(c, "%s HTTP/1.1\r\nHost: %s\r\n\r\n", asked, host)
			answer, err := http.ReadResponse(bufio.NewReader(c), nil)
			c.Close()
			// Smokescreen's own refusal; a connection that merely failed has another status.
			if err != nil || answer.StatusCode != http.StatusProxyAuthRequired {
				t.Errorf("%s: got %v %v", asked, answer, err)
			}
		}
	}
}

// The whole process, since main is what silences the logs and drops the onward proxies.
func TestSaysNothingOfARequestAndTakesNoOnwardProxy(t *testing.T) {
	if os.Getenv("EGRESS_AS_PROCESS") == "1" {
		main()
		return
	}
	const other = "http://127.0.0.1:9"
	process := exec.Command(os.Args[0], "-test.run=^"+t.Name()+"$")
	process.Env = append(os.Environ(), "EGRESS_AS_PROCESS=1", "HTTP_PROXY="+other,
		"HTTPS_PROXY="+other, "http_proxy="+other, "https_proxy="+other)
	var said bytes.Buffer
	process.Stdout, process.Stderr = &said, &said
	if err := process.Start(); err != nil {
		t.Fatal(err)
	}
	stop := func() { process.Process.Kill(); process.Wait() }
	defer stop()
	// Nobody is at 192.0.2.1 and it is no private address, so a refusal of it means that the
	// onward proxy, which is one, was what the gateway went to.
	for _, asked := range []string{"GET http://signed.invalid/?key=generated-secret",
		"CONNECT signed.invalid:443", "GET http://192.0.2.1/?key=generated-secret",
		"CONNECT 192.0.2.1:443"} {
		var c net.Conn
		var err error
		for tries := 0; tries < 100; tries++ {
			if c, err = net.Dial("tcp", "127.0.0.1:4750"); err == nil {
				break
			}
			time.Sleep(50 * time.Millisecond)
		}
		if err != nil {
			t.Fatal(err)
		}
		fmt.Fprintf(c, "%s HTTP/1.1\r\nHost: signed.invalid\r\nCookie: generated-secret\r\nConnection: close\r\n\r\n", asked)
		c.SetReadDeadline(time.Now().Add(time.Second))
		if answer, err := http.ReadResponse(bufio.NewReader(c), nil); err == nil &&
			(answer.StatusCode < 400 || answer.StatusCode == http.StatusProxyAuthRequired) {
			t.Errorf("%s: went to the onward proxy, answered %d", asked, answer.StatusCode)
		}
		c.Close()
	}
	stop()
	if text := said.String(); strings.Contains(text, "signed.invalid") || strings.Contains(text, "generated-secret") {
		t.Errorf("a request was written to the log: %s", text)
	}
}

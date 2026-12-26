package main

import (
	"bufio"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"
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

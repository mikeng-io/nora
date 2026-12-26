package main

// The whole program over a stand-in for Instagram: this test binary, started with `outsideEnv` set,
// is `run` with fakeig for its session. The Python suite starts it, kills it in the middle of
// an act and starts it again.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"sync/atomic"
	"testing"
	"time"

	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
	gateway "instagram-bridge/internal/gateway/instameow"
	"instagram-bridge/internal/gateway/instameow/fakeig"
	httptransport "instagram-bridge/internal/transport/http"

	"go.mau.fi/mautrix-meta/pkg/instameow/slidetypes"
	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
)

const (
	// outsideEnv is the address of whoever plays Instagram's servers: it is told of every effect,
	// answers when it wants to, and says what somebody wrote.
	outsideEnv = "NORA_TEST_OUTSIDE"
	// anotherEnv is what recognises a second service, which no deployment has.
	anotherEnv = "NORA_TEST_ANOTHER_RECOGNISER"
)

func TestMain(m *testing.M) {
	if outside := os.Getenv(outsideEnv); outside != "" {
		bridge.JournalRetry, stopWithin = 100*time.Millisecond, 3*time.Second
		os.Exit(run(os.Args[1:], standInFor(outside)))
	}
	os.Exit(m.Run())
}

func standInFor(address string) *standIn {
	session := &outside{IG: &fakeig.IG{}, address: address}
	return &standIn{
		options: func(o *gateway.Options) {
			o.State, o.Detail, o.Connected = domain.StateAuthenticated, "", true
			o.Self = domain.Self{FBID: fmt.Sprint(fakeig.SelfFBID), IGID: "10000009", Username: "nora_example"}
			o.Client, o.Upload, o.DocIssuer = session, session.Upload, &outsideLikes{outside: session}
		},
		started: func(parts bridgeParts) {
			if err := parts.part.Callers.Add(httptransport.Caller{Name: "another"}, os.Getenv(anotherEnv)); err != nil {
				panic(err)
			}
			go session.listen(parts)
		},
	}
}

// outside is a session whose effects all happen at its address.
type outside struct {
	*fakeig.IG
	address string
	sent    atomic.Int64
}

// happened tells the outside of one effect. An error is a connection that broke after it.
func (o *outside) happened(ctx context.Context, what string, said any) error {
	raw, err := json.Marshal(map[string]any{"what": what, "said": said})
	if err != nil {
		return err
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, o.address+"/happened", bytes.NewReader(raw))
	if err != nil {
		return err
	}
	answer, err := http.DefaultClient.Do(request)
	if err != nil {
		return errors.New("the connection broke before an answer")
	}
	return answer.Body.Close()
}

func (o *outside) named(message *slidetypes.SentMessage) {
	message.MessageID = fmt.Sprintf("mid.$%d.%d", os.Getpid(), o.sent.Add(1))
	message.TimestampMS.Time = time.Now()
}

func (o *outside) SendMessage(ctx context.Context, req *slidetypes.SendTextRequest) (*slidetypes.SendTextResponse, error) {
	answer, err := o.IG.SendMessage(ctx, req)
	if err != nil {
		return nil, err
	}
	o.named(&answer.Message)
	return answer, o.happened(ctx, "send", map[string]any{
		"room": req.IGThreadIGID, "text": req.Text.Value, "reply_to": req.ReplyToMessageID, "mentions": req.Mentions})
}

func (o *outside) SendMedia(ctx context.Context, req *slidetypes.SendMediaRequest) (*slidetypes.SendMediaResponse, error) {
	answer, err := o.IG.SendMedia(ctx, req)
	if err != nil {
		return nil, err
	}
	o.named(&answer.Message)
	return answer, o.happened(ctx, "send a file", map[string]any{"room": req.ThreadID})
}

func (o *outside) SendReaction(ctx context.Context, req *slidetypes.CreateReactionRequest) (*slidetypes.SendReactionResponse, error) {
	answer, err := o.IG.SendReaction(ctx, req)
	if err != nil {
		return nil, err
	}
	return answer, o.happened(ctx, "react", req.Input)
}

func (o *outside) SetTyping(ctx context.Context, thread string, typing bool) error {
	if err := o.IG.SetTyping(ctx, thread, typing); err != nil {
		return err
	}
	return o.happened(ctx, "show typing", map[string]any{"room": thread, "typing": typing})
}

// outsideLikes is a like and an unlike, which happen at the session's address too.
type outsideLikes struct {
	fakeig.Likes
	outside *outside
}

func (l *outsideLikes) MakeDocRequest(
	ctx context.Context, endpoint, referer, friendlyName, docID string, variables []byte,
) (*http.Response, []byte, error) {
	resp, raw, err := l.Likes.MakeDocRequest(ctx, endpoint, referer, friendlyName, docID, variables)
	if err != nil {
		return resp, raw, err
	}
	return resp, raw, l.outside.happened(ctx, friendlyName, map[string]any{"document": docID})
}

// arrival is a message somebody wrote, or what became of the session.
type arrival struct {
	Session string `json:"session"`

	ID     string `json:"id"`
	Room   string `json:"room"`
	Sender int64  `json:"sender"`
	Text   string `json:"text"`
	At     int64  `json:"at"`
}

// ofTheSession is what the library tells when the socket is lost, is back, or the account is
// signed out.
func ofTheSession(what string) slidetypes.ClientEvent {
	switch what {
	case "lost":
		return &slidetypes.Disconnected{Error: errors.New("the socket broke"), FailureCount: 1}
	case "back":
		return &slidetypes.Connected{}
	case "signed out":
		return &slidetypes.AuthError{Error: httpclient.ErrTokenInvalidated}
	}
	panic("nothing of a session's is called " + what)
}

func (one arrival) event() slidetypes.ClientEvent {
	if one.Session != "" {
		return ofTheSession(one.Session)
	}
	message := &slidetypes.Message{MessageID: one.ID, SenderFBID: one.Sender, ThreadFBID: one.Room, TextBody: one.Text}
	message.TimestampMS.Time = time.UnixMilli(one.At)
	return &slidetypes.Delta{ThreadIGID: one.Room, Data: &slidetypes.NewMessageEvent{Message: message}}
}

// listen hands over what arrived, in order and as the socket would: from the beginning after a
// start, and only while capture lets the supervisor connect.
func (o *outside) listen(parts bridgeParts) {
	for next := 0; ; time.Sleep(50 * time.Millisecond) {
		if !parts.sink.UpstreamOK() {
			continue
		}
		arrived, err := o.arrivals()
		if err != nil {
			slog.Warn("the stand-in for instagram does not answer")
			continue
		}
		for ; next < len(arrived); next++ {
			if err := parts.gateway.Deliver(context.Background(), arrived[next].event()); err != nil {
				panic(err)
			}
		}
	}
}

func (o *outside) arrivals() ([]arrival, error) {
	answer, err := http.Get(o.address + "/arrivals")
	if err != nil {
		return nil, err
	}
	defer answer.Body.Close()
	var arrived []arrival
	return arrived, json.NewDecoder(answer.Body).Decode(&arrived)
}

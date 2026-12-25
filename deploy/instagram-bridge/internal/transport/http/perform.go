package httptransport

// One operation, done at Instagram. What is wrong with it is found before anything is sent: once a
// part of it went, nothing may say that it did not.

import (
	"context"
	"errors"
	"slices"

	"instagram-bridge/internal/app"
	"instagram-bridge/internal/bridge"
	"instagram-bridge/internal/domain"
)

// ending is how an act ended, in the words of its row. `detail` is never Instagram's own text.
type ending struct {
	state          string
	reason, detail string
	messages       []string
	sentMS         *int64
}

func rejected(reason, detail string) ending {
	return ending{state: bridge.ActionRejected, reason: reason, detail: detail}
}

func uncertain(reason, detail string) ending {
	return ending{state: bridge.ActionUncertain, reason: reason, detail: detail}
}

func (p *Part) perform(ctx context.Context, op *operation) ending {
	room, err := domain.ParseThreadFBID(op.room())
	if err != nil {
		return rejected("no_such_room", "the room is no chat of instagram's")
	}
	switch op.Kind {
	case "send":
		return p.send(ctx, room, op)
	case "react":
		return p.react(ctx, room, op)
	case "show_typing":
		if err := p.App.Typing(ctx, room, true); err != nil {
			return failed(err)
		}
		return ending{state: bridge.ActionConfirmed}
	}
	return rejected(outcomeUnsupported, "not supported by instagram")
}

func (p *Part) send(ctx context.Context, room domain.ThreadFBID, op *operation) ending {
	replyTo := ""
	if op.Quote != nil {
		replyTo = orEmpty(op.Quote.ID)
	}
	if replyTo != "" {
		if _, err := domain.ParseMessageID(replyTo); err != nil {
			return rejected("invalid", "the quoted message has no id of instagram's")
		}
	}
	wire := make([]bridge.WireMention, 0, len(op.Mentions))
	for _, m := range op.Mentions {
		if _, err := domain.ParseFBID(m.Account); err != nil || m.Start < 0 || m.Length < 0 {
			return rejected("invalid", "a mention names no account of instagram's")
		}
		wire = append(wire, bridge.WireMention{
			Start: m.Start, Length: m.Length, Recipient: m.Account, Handle: orEmpty(m.Handle)})
	}
	uploads := make([]domain.Upload, 0, len(op.Attachments))
	for _, file := range op.Attachments {
		data, state := p.held(file.Key)
		if state != outcomeOK {
			return rejected("no_such_file", "the bridge does not hold the file")
		}
		uploads = append(uploads, domain.Upload{Filename: file.Name, MimeType: file.MediaType, Data: data})
	}
	if op.Text == "" && len(uploads) == 0 {
		return rejected("invalid", "there is nothing to send")
	}

	end := ending{state: bridge.ActionConfirmed}
	took := func(sent domain.Sent) {
		if len(end.messages) == 0 && sent.TimestampMS > 0 {
			end.sentMS = &sent.TimestampMS
		}
		end.messages = append(end.messages, sent.ID)
	}
	if op.Text != "" {
		text, spliced := bridge.SpliceMentions(op.Text, wire)
		mentions := make([]domain.Mention, 0, len(spliced))
		for _, m := range spliced {
			mentions = append(mentions, domain.Mention(m))
		}
		sent, err := p.App.SendText(ctx, room, text, mentions, replyTo)
		if err != nil {
			return failed(err)
		}
		took(sent)
	}
	for _, upload := range uploads {
		sent, err := p.App.SendMedia(ctx, room, upload, replyTo)
		if err != nil && len(end.messages) > 0 {
			return uncertain("partial", "some of it was sent; what became of the rest is unknown")
		}
		if err != nil {
			return failed(err)
		}
		took(sent)
	}
	return end
}

func (p *Part) react(ctx context.Context, room domain.ThreadFBID, op *operation) ending {
	message, err := domain.ParseMessageID(orEmpty(op.Subject))
	if err != nil {
		return rejected("invalid", "instagram names a message by its id alone")
	}
	if op.Emoji == "" {
		return rejected("invalid", "a reaction, and taking one away, needs its emoji")
	}
	confirmed, err := p.App.React(ctx, room, message, op.Emoji, op.Remove)
	if err != nil {
		return failed(err)
	}
	if !confirmed { // accepted, and the message as it was returned does not show it
		return uncertain("unconfirmed", "the reaction was accepted and is not shown yet")
	}
	return ending{state: bridge.ActionConfirmed}
}

// notDone are the failures after which Instagram has definitely not done it.
var notDone = []string{"checkpoint", "unavailable", "too_large", "unsupported", "invalid", "upstream"}

// failed tells what was not done from what may have been. A room that could not be looked up was
// never written to, whatever broke.
func failed(err error) ending {
	reason := failureOf(err)
	if slices.Contains(notDone, reason) {
		return rejected(reason, "it was not done")
	}
	if lookup := (*app.ThreadLookupError)(nil); errors.As(err, &lookup) {
		return rejected("unavailable", "the chat could not be looked up, so nothing was sent")
	}
	return uncertain(reason, "instagram's answer was lost")
}

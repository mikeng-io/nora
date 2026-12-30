package httptransport

// One operation, done at Instagram. What is wrong with it is found before anything is sent: once a
// part of it went, nothing may say that it did not.

import (
	"context"
	"errors"
	"log/slog"
	"mime"
	"slices"
	"strings"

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
		if end := p.elsewhere(ctx, replyTo, op); end != nil {
			return *end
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
	if !bridge.MentionsFit(op.Text, wire) {
		return rejected("invalid", "the mentions overlap, or name a place outside the text")
	}
	// All files are looked at before anything is sent, and each is loaded when its turn comes.
	// Together they may be no larger than one, as at every bridge.
	var together int64
	for _, file := range op.Attachments {
		if file.Animated { // Instagram plays a GIF, and has no word for a video that is one
			return rejected(outcomeUnsupported, "instagram plays no video as an animation")
		}
		if kind, _, err := mime.ParseMediaType(file.MediaType); err != nil || !strings.Contains(kind, "/") {
			return rejected("invalid", "a file has no media type")
		}
		record, there := p.Custody.Stat(file.Key)
		if !there {
			return rejected("no_such_file", "the bridge does not hold the file")
		}
		if record.Size == 0 || record.Size > bridge.MaxAttachmentBytes {
			return rejected("invalid", "a file is empty or too large")
		}
		if together += record.Size; together > bridge.MaxAttachmentBytes {
			return rejected("files_too_large", "the files are too large for one message")
		}
	}
	if op.Text == "" && len(op.Attachments) == 0 {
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
	for _, file := range op.Attachments {
		data, state := p.held(file.Key)
		if state != outcomeOK { // it went after it was looked at
			if len(end.messages) > 0 {
				return uncertain("partial", "some of it was sent, and a file of the rest is gone")
			}
			return rejected("no_such_file", "the bridge does not hold the file")
		}
		sent, err := p.App.SendMedia(ctx, room,
			domain.Upload{Filename: file.Name, MimeType: file.MediaType, Data: data}, replyTo)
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
	if end := p.elsewhere(ctx, message.String(), op); end != nil {
		return *end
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

// elsewhere ends an act about a message of another room: the authority to act is for one room, and
// Instagram takes a message's id in any. An older message Nora has nowhere goes on.
func (p *Part) elsewhere(ctx context.Context, messageID string, op *operation) *ending {
	another, err := p.Store.InAnotherRoom(ctx, messageID, op.room())
	end := rejected("other_room", "the message is of another room")
	if err != nil {
		slog.ErrorContext(ctx, "action store unavailable", "step", "find the message")
		end = rejected("unavailable", "the message could not be looked up, so nothing was sent")
	}
	if err == nil && !another {
		return nil
	}
	return &end
}

// notDone are the failures after which Instagram has definitely not done it.
var notDone = []string{"checkpoint", "unavailable", "too_large", "unsupported", "invalid", "upstream"}

// failed tells what was not done from what may have been. A room that could not be looked up was
// never written to, whatever broke.
func failed(err error) ending {
	reason := failureOf(err)
	if errors.Is(err, domain.ErrRepeated) {
		return uncertain(reason, "a request that was sent again was refused, and the first may have been carried out")
	}
	if slices.Contains(notDone, reason) {
		return rejected(reason, "it was not done")
	}
	if lookup := (*app.ThreadLookupError)(nil); errors.As(err, &lookup) {
		return rejected("unavailable", "the chat could not be looked up, so nothing was sent")
	}
	return uncertain(reason, "instagram's answer was lost")
}

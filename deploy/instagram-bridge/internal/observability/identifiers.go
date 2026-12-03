package observability

import (
	"log/slog"
	"strings"
)

const (
	ConversationIDKey = "gen_ai.conversation.id"
	UserIDKey         = "user.id"
	UserNameKey       = "user.name"
	MessagingFBIDKey  = "instagram.fbid"
)

// Identifier is a structured log field created with a collector-hashed key.
type Identifier struct {
	key   string
	value string
}

func ConversationID(value string) Identifier {
	return Identifier{ConversationIDKey, value}
}

func UserID(value string) Identifier {
	return Identifier{UserIDKey, value}
}

func (id Identifier) LogAttr() slog.Attr {
	if id.key == "" {
		return slog.Attr{}
	}
	value := strings.ReplaceAll(id.value, "\r", "\\r")
	value = strings.ReplaceAll(value, "\n", "\\n")
	return slog.String(id.key, value)
}

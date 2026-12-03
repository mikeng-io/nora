package observability

import "log/slog"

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
	return slog.String(id.key, id.value)
}

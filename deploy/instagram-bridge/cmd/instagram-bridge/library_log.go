package main

import (
	"context"
	"encoding/json"
	"log/slog"

	"github.com/rs/zerolog"
)

// instameowLogWriter forwards library messages and typed severity. Arbitrary
// library fields can carry request URLs, headers, and GraphQL payloads.
type instameowLogWriter struct{}

func (w instameowLogWriter) Write(p []byte) (int, error) {
	return w.WriteLevel(zerolog.InfoLevel, p)
}

func (instameowLogWriter) WriteLevel(level zerolog.Level, p []byte) (int, error) {
	var event struct {
		Message string `json:"message"`
	}
	if err := json.Unmarshal(p, &event); err != nil {
		return 0, err
	}
	var severity slog.Level
	switch {
	case level >= zerolog.ErrorLevel:
		severity = slog.LevelError
	case level >= zerolog.WarnLevel:
		severity = slog.LevelWarn
	case level < zerolog.InfoLevel:
		severity = slog.LevelDebug
	default:
		severity = slog.LevelInfo
	}
	slog.Log(context.Background(), severity, event.Message, "logger", "instameow")
	return len(p), nil
}

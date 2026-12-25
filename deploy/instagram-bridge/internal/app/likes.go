package app

import (
	"context"
	"errors"
	"log/slog"

	"instagram-bridge/internal/domain"
)

// DetailStarting is the session's detail before its first check has ended.
const DetailStarting = "starting"

// Likes is this account's own like on one post or story frame.
type Likes interface {
	SetLiked(ctx context.Context, target domain.LikeTarget, liked bool) error
	Liked(ctx context.Context, target domain.LikeTarget) (bool, error)
}

// WithLikes adds the like use cases; a service without them answers ErrUnsupported.
func (s *Service) WithLikes(port Likes) *Service {
	s.likes = port
	return s
}

// likesReady is the gate both like use cases pass before anything reaches Instagram.
func (s *Service) likesReady() error {
	if snap, err := s.ready(); err != nil {
		if snap.State != domain.StateAuthenticated && snap.Detail == DetailStarting {
			// Nobody has asked Instagram yet, so nothing says that a person is needed.
			return ErrRebuilding
		}
		return err
	}
	if s.likes == nil {
		return domain.ErrUnsupported
	}
	return nil
}

// SetLiked likes or unlikes one target, once. One latch stops both kinds of write: an action
// block earned by a like also stops comments, and the other way round.
func (s *Service) SetLiked(ctx context.Context, target domain.LikeTarget, liked bool) error {
	if err := s.likesReady(); err != nil {
		return err
	}
	if s.ledger == nil {
		return domain.ErrLedgerUnavailable
	}
	err := s.ledger.Update(s.now(), func(led *domain.CommentLedger) error {
		if led.Blocked != nil {
			return blockedError(led.Blocked.Reason)
		}
		return errNoChange
	})
	if !errors.Is(err, errNoChange) {
		return err
	}
	err = s.likes.SetLiked(ctx, target, liked)
	s.latchBlock(ctx, err)
	return err
}

// latchBlock stops every write when err is Instagram's action block, and does nothing otherwise.
func (s *Service) latchBlock(ctx context.Context, err error) {
	var blocked *domain.ActionBlocked
	if !errors.As(err, &blocked) {
		return
	}
	slog.ErrorContext(ctx, "instagram signalled an action block on a like; every write is latched off",
		"reason", blocked.Reason)
	if lerr := s.ledger.Update(s.now(), func(led *domain.CommentLedger) error {
		led.Block(blocked.Reason, s.now())
		return nil
	}); lerr != nil {
		slog.ErrorContext(ctx, "the writes-off latch could not be stored", "code", ledgerCode(lerr))
	}
}

// Liked reads whether this account likes the target now. A block it earns latches like a like's.
func (s *Service) Liked(ctx context.Context, target domain.LikeTarget) (bool, error) {
	if err := s.likesReady(); err != nil {
		return false, err
	}
	if s.ledger == nil {
		return false, domain.ErrLedgerUnavailable
	}
	is, err := s.likes.Liked(ctx, target)
	s.latchBlock(ctx, err)
	return is, err
}

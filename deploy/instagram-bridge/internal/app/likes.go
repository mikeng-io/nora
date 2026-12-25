package app

import (
	"context"
	"errors"
	"log/slog"

	"instagram-bridge/internal/domain"
)

// DetailStarting is the session's detail before its first check has ended.
const DetailStarting = "starting"

// OwnActs are what this account does of its own accord: a like on one post or story frame, a
// follow of one account and a comment of its own on one post.
type OwnActs interface {
	SetLiked(ctx context.Context, target domain.LikeTarget, liked bool) error
	Liked(ctx context.Context, target domain.LikeTarget) (bool, error)
	Follow(ctx context.Context, account domain.IGID) error
	Following(ctx context.Context, account domain.IGID) (following, requested bool, err error)
	CommentOn(ctx context.Context, media domain.MediaID, text string) error
}

// WithOwnActs adds these use cases; a service without them answers ErrUnsupported.
func (s *Service) WithOwnActs(port OwnActs) *Service {
	s.acts = port
	return s
}

// actsReady is the gate each of them passes before anything reaches Instagram.
func (s *Service) actsReady() error {
	if snap, err := s.ready(); err != nil {
		if snap.State != domain.StateAuthenticated && snap.Detail == DetailStarting {
			// Nobody has asked Instagram yet, so nothing says that a person is needed.
			return ErrRebuilding
		}
		return err
	}
	if s.acts == nil {
		return domain.ErrUnsupported
	}
	return nil
}

// write sends one act, once, unless writes are latched off. One latch stops every kind of write: an
// action block earned by a like also stops follows and comments, and the other way round.
func (s *Service) write(ctx context.Context, send func() error) error {
	if err := s.actsReady(); err != nil {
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
	err = send()
	s.latchBlock(ctx, err)
	return err
}

// SetLiked likes or unlikes one target.
func (s *Service) SetLiked(ctx context.Context, target domain.LikeTarget, liked bool) error {
	return s.write(ctx, func() error { return s.acts.SetLiked(ctx, target, liked) })
}

// Follow follows one account, or asks a private one.
func (s *Service) Follow(ctx context.Context, account domain.IGID) error {
	return s.write(ctx, func() error { return s.acts.Follow(ctx, account) })
}

// CommentOn writes one comment of its own on a post, never under another comment.
func (s *Service) CommentOn(ctx context.Context, media domain.MediaID, text string) error {
	return s.write(ctx, func() error { return s.acts.CommentOn(ctx, media, text) })
}

// latchBlock stops every write when err is Instagram's action block, and does nothing otherwise.
func (s *Service) latchBlock(ctx context.Context, err error) {
	var blocked *domain.ActionBlocked
	if !errors.As(err, &blocked) {
		return
	}
	slog.ErrorContext(ctx, "instagram signalled an action block; every write is latched off",
		"reason", blocked.Reason)
	if lerr := s.ledger.Update(s.now(), func(led *domain.CommentLedger) error {
		led.Block(blocked.Reason, s.now())
		return nil
	}); lerr != nil {
		slog.ErrorContext(ctx, "the writes-off latch could not be stored", "code", ledgerCode(lerr))
	}
}

// read is the gate of a state read. A block it earns latches like a write's.
func (s *Service) read(ctx context.Context, ask func() error) error {
	if err := s.actsReady(); err != nil {
		return err
	}
	if s.ledger == nil {
		return domain.ErrLedgerUnavailable
	}
	err := ask()
	s.latchBlock(ctx, err)
	return err
}

// Liked reads whether this account likes the target now.
func (s *Service) Liked(ctx context.Context, target domain.LikeTarget) (is bool, err error) {
	err = s.read(ctx, func() (e error) { is, e = s.acts.Liked(ctx, target); return })
	return is, err
}

// Following reads whether this account follows the other, or has asked to.
func (s *Service) Following(ctx context.Context, account domain.IGID) (following, requested bool, err error) {
	err = s.read(ctx, func() (e error) { following, requested, e = s.acts.Following(ctx, account); return })
	return following, requested, err
}

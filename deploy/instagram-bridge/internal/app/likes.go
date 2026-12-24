package app

import (
	"context"
	"errors"
	"log/slog"

	"instagram-bridge/internal/domain"
)

// DetailStarting is the session's detail before its first check has ended.
const DetailStarting = "starting"

// Likes is this account's own like on one post.
type Likes interface {
	SetLiked(ctx context.Context, media domain.MediaID, liked bool) error
	Liked(ctx context.Context, media domain.MediaID) (bool, error)
}

// WithLikes adds the like use cases; a service without them answers ErrUnsupported.
func (s *Service) WithLikes(port Likes) *Service {
	s.likes = port
	return s
}

// likeTarget is the gate both like use cases pass before anything reaches Instagram.
func (s *Service) likeTarget(code domain.Shortcode) (domain.MediaID, error) {
	if snap, err := s.ready(); err != nil {
		if snap.State != domain.StateAuthenticated && snap.Detail == DetailStarting {
			// Nobody has asked Instagram yet, so nothing says that a person is needed.
			return domain.MediaID{}, ErrRebuilding
		}
		return domain.MediaID{}, err
	}
	if s.likes == nil {
		return domain.MediaID{}, domain.ErrUnsupported
	}
	return code.MediaID()
}

// SetLiked likes or unlikes one post, once. One latch stops both kinds of write: an action
// block earned by a like also stops comments, and the other way round.
func (s *Service) SetLiked(ctx context.Context, code domain.Shortcode, liked bool) error {
	media, err := s.likeTarget(code)
	if err != nil {
		return err
	}
	if s.ledger == nil {
		return domain.ErrLedgerUnavailable
	}
	err = s.ledger.Update(s.now(), func(led *domain.CommentLedger) error {
		if led.Blocked != nil {
			return blockedError(led.Blocked.Reason)
		}
		return errNoChange
	})
	if !errors.Is(err, errNoChange) {
		return err
	}
	err = s.likes.SetLiked(ctx, media, liked)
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

// Liked reads whether this account likes the post now. A block it earns latches like a like's.
func (s *Service) Liked(ctx context.Context, code domain.Shortcode) (bool, error) {
	media, err := s.likeTarget(code)
	if err != nil {
		return false, err
	}
	if s.ledger == nil {
		return false, domain.ErrLedgerUnavailable
	}
	is, err := s.likes.Liked(ctx, media)
	s.latchBlock(ctx, err)
	return is, err
}

package instameow

// Roster: who is in one group thread, in BOTH id spaces. It answers about people,
// not the bridge; without it `member_list` cannot say who is in a room,
// `location_read` refuses, and an outbound @-mention goes out as plain text.

// `fbid` is `interop_messaging_user_fbid`, the MESSAGING identity that an inbound
// `sender_fbid` and an @-mention carry. `igid` is `User.ID`, the PUBLIC id that
// `GetProfile` and the story read take; it is NOT a messaging address.

// Neither id derives from the other and their shapes overlap (both can be long decimals), so the
// wire carries both, named, and nothing downstream guesses which space a number is from.

// `Users[]` DOES NOT INCLUDE SELF (measured on the live room): the viewer sits in
// `ThreadInfo.Viewer`/`ViewerID`. Nora missing is correct and must not be "fixed":
// `nora.agent.room` excludes her too, since a counted self is a stranger that makes `location_read` refuse.

// The self filter below is belt and braces, not the mechanism: it makes the
// contract true by construction, and logs when it drops something, which means
// the measurement above stopped being true.

// Fail closed, never under-report: `Whereis` checks every reported account against
// the location circle, so a forgotten member is a disclosure against an unchecked room.
// No thread, no users, or a user with no messaging id is a 500, never a short list.

// A `location = true` room waives the `unnamed > 0` refusal, so an account nobody
// can name no longer stops a disclosure there: a smaller margin is a reason to
// stay strict, not to relax.

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strconv"

	"instagram-bridge/internal/domain"

	"go.mau.fi/mautrix-meta/pkg/instameow/slidetypes"
)

var (
	// errNoThread is a read that came back without the thread. Distinct from
	// an empty member list because they mean different things to an operator:
	// one is a thread id that names nothing, the other is a thread that reads
	// as having nobody in it.
	errNoThread = domain.Classify(domain.ErrUpstreamRejected, errors.New("thread read returned no thread"))
	// errEmptyRoster is a thread that read back with no users at all. A group
	// Nora is in always has at least one other member, so this is the read
	// failing, not the room emptying — and reporting it as an empty roster is
	// the one answer that would be acted on as «there is nobody here».
	errEmptyRoster = domain.Classify(domain.ErrUpstreamRejected, errors.New("thread read returned no members"))
)

// readRoster reads one thread's membership.
//
// `selfFBID` is the viewer's own `interop_messaging_user_fbid`, or 0 when the
// bridge does not know it. It is used only to drop self if the library ever
// starts including the viewer in `Users[]` — see the file header for why that
// is a guard rather than the mechanism.
func readRoster(
	ctx context.Context, cli Client, shortThreadID string, selfFBID int64,
) (domain.Thread, error) {
	// The SHORT id, like every other read and like four of the five sends.
	// `GetThreadInfoRequest.ThreadFBID` says so on the field itself, and this
	// is the id the three-person roster was measured with.
	req := slidetypes.MakeGetThreadInfoRequest(shortThreadID)
	resp, err := call(ctx, "instagram.GetThread", nil, func(ctx context.Context) (*slidetypes.ThreadInfoResponse, error) {
		return cli.GetThread(ctx, req)
	})
	if err != nil {
		return domain.Thread{}, err
	}
	if resp == nil || resp.ThreadInfo.AsIGDirectThread == nil {
		return domain.Thread{}, fmt.Errorf("%w: %s", errNoThread, shortThreadID)
	}
	info := resp.ThreadInfo.AsIGDirectThread
	members := make([]domain.Member, 0, len(info.Users))
	dropped := 0
	for _, user := range info.Users {
		if user == nil {
			// Not a member we can drop quietly: a nil row is a row whose
			// account we cannot name, and the whole read is refused rather
			// than silently shortened.
			return domain.Thread{}, fmt.Errorf(
				"%w: thread %s returned a null user row", errNoThread, shortThreadID)
		}
		if user.InteropMessagingUserFBID == 0 {
			// Refused, not skipped. A member with no messaging id cannot be
			// mentioned, cannot be matched against a sender, and cannot be
			// mapped in identity.toml — so keeping the other rows would hand
			// back a room that is short by one, which is the direction that
			// lets a disclosure through.
			return domain.Thread{}, domain.Classify(domain.ErrUpstreamRejected, fmt.Errorf(
				"thread %s returned a member with no interop_messaging_user_fbid "+
					"(igid=%q username=%q); refusing the whole roster rather than "+
					"under-report the room",
				shortThreadID, user.ID, user.Username))
		}
		fbid := strconv.FormatInt(user.InteropMessagingUserFBID, 10)
		if selfFBID != 0 && user.InteropMessagingUserFBID == selfFBID {
			dropped++
			continue
		}
		members = append(members, domain.Member{
			FBID:     fbid,
			IGID:     user.ID,
			Username: user.Username,
			FullName: user.FullName,
		})
	}
	if dropped > 0 {
		// Measured 2026-09-22: this never fires, because `Users[]` carries the
		// other participants and the viewer rides in `ThreadInfo.Viewer`. The
		// day it does fire, the measurement the Python side's "Nora is
		// excluded by the wire" comment rests on has changed.
		slog.WarnContext(ctx, "roster dropped self rows from Users[]: the measured "+
			"shape does NOT include the viewer, so this is a library change worth reading",
			"room", shortThreadID, "dropped", dropped)
	}
	if len(members) == 0 {
		return domain.Thread{}, fmt.Errorf("%w: %s", errEmptyRoster, shortThreadID)
	}
	return domain.Thread{
		Title:   info.ThreadTitle,
		IsGroup: info.IsGroup,
		Members: members,
	}, nil
}

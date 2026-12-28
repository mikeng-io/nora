---
class: design
subject: how two platform accounts become one identity, by both holders' consent
owns:
  - account link
  - bilateral consent
  - canonical alias
  - unlink
  - link code: "a short-lived, single-use code a person carries from one of their accounts to another, which brings the two into one link request and approves nothing"
area: identity
links:
  - {to: docs/design/identity/identity.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
---

# Linking accounts

A **link** asserts that two accounts belong to one [identity](identity.md).
Discovery cannot establish it: a platform authenticates an account on that
platform, not a person across platforms. Matching names, a phone number typed in,
a shared server or an operator's suggestion prove nothing.

## Consent is bilateral

- **Both holders** authenticate as their own exact account and explicitly approve
  the same link. Authentication proves control; approval is a separate act that
  consents to the identity change.
- An operator may facilitate a request. An operator cannot supply either
  approval, and registering an account never attaches it to an existing identity.
- Accounts under one controller can still be different identities. A link is
  neither delegation nor attribution of an agent's acts to its controller.
- The request names the exact accounts by platform and identifier, the surviving
  identity and the effect. Changing any of these, or the identity, ownership or
  authority state seen at approval, voids the approvals.
- An approval is short-lived, single-use and bound to its request. Refusal,
  cancellation or expiry leaves the accounts unlinked. A forwarded challenge or a
  replayed message approves nothing.
- Proofs and approvals reach the holders privately, never in a shared room.

## Carrying a code

Nobody has to know an account's identifier to link it. A person starts from the private
chat of an account they hold:

1. They send `!!!link`, and Nora answers there with a **link code**.
2. They send `!!!link` and the code from the private chat of their other account.
3. Nora opens the request, naming both exact accounts, and tells each side the effect:
   one identity, holding whatever either may do, with one private conversation with her
   that both accounts can ask about.
4. The account that brought the code approves, then the account that asked for it. Both
   are told when it is done.

- **The code only brings two accounts together.** Both approvals stand after it. Without
  the first, a person could be talked into sending a stranger's code; without the second,
  a code that leaked would let a stranger in.
- **An identity that holds a management action links from no chat.** Its side is given in
  the portal, which can both show a link code and take one, with the passkey or second
  factor an [administrator](../web/sign-in.md#fresh-proof) always has. That proof stands
  for any account already bound to their identity, and a phone's chats can neither supply
  nor add it.
- These private messages are read from any account, whether or not it is allowed a
  [direct room](direct-messages.md#admission), and they open none.
- An account that is not registered is first registered as an identity of its own, then
  linked.
- **The identity registered first survives**, and nobody chooses. One that holds a management
  action always survives one that does not. The survivor keeps its own passkeys and second
  factors and the other's end, because the sign-in service cannot move them; the holder
  who loses them is told before approving.
- **An account brought in does not hand its identity on.** While an account the identity held
  before that link is still there, only such an account can give the side that would end.
- An unregistered account is answered only when it brings a live code, or while somebody [waits for
  their first](#the-first-account), so a stranger learns nothing. A code that appears in a room she records is void.
- Code reads every step. No model sees one, and none enters a transcript.
- Nora never suggests a link and never asks whether two accounts are one person.

## The first account

An identity made with the [set-up link](../system/connections.md#set-up-from-nothing) has a passkey and no
account. Its first is **claimed**, not linked, because there is no second holder to ask:

1. In the portal, with their passkey, the person says that they are about to write to Nora. She answers where: her
   number or public name on each platform she has an account on, as its bridge tells it at that moment. What it can't tell
   is said to be unknown, never taken from the settings.
2. They send her `!!!link` in private from their account, and she answers there with a code
   and whose sign-in it would add the chat to.
3. They type the code in the portal. The page shows which account it came from, by platform, name and the last
   digits of a number, and says to type only a code read in one's own chat. They confirm with their passkey.
4. She says in the chat that it is done, and how it is undone from there.

- **One wait goes on wherever the person does.** Asking anew ends the wait before it, so a page that is loaded anew and another
  tab go on with the same one, and on another device the code is typed without asking.
- **It proves both ends.** Only whoever reads that private chat has the code, and only whoever holds the passkey can
  use it. It needs no sign-in at the platform, so it works wherever Nora is written to in private.
- **Only for an identity that holds no chat account now.** One that only tells where somebody is can't be linked and is
  no first. The second is linked like anybody's. Only one that holds a management action can wait for its first.
- **The account must be nobody's yet.** One that was registered [by itself](registration.md) and never signed in, linked or
  was allowed more than its member list gave counts as nobody's, and what it said stays its own. One that is suspended,
  denied something or said no to something does not, nor one Nora has exchanged private words with: whoever held the
  account would read them. Any other is refused, and is a link with
  both approvals.
- **A code given while somebody waits claims and does nothing else**, and a link code never claims.
- **All of it is checked again when it is confirmed**, and a few wrong codes end the wait.
- **She answers strangers only while somebody waits**, for some minutes. The code is as short-lived and used once as
  any, says that it adds the chat to somebody's sign-in and is never to be given to anybody, and is worth nothing to who holds no passkey here.
- **Where a chat shows one of an account's two addresses**, a number or the platform's own id, and Nora knows an account
  there by the other kind alone, nobody can say whether they are the same. The claim is refused: one account is never two
  identities. They claim from a chat that shows both, which one on Instagram never does, or on another platform. Or the
  operator at the host, who needs a source checkout for it, [names as administrator](access.md#two-records-one-meaning)
  the identity that has the account already.
- It is recorded as the person's act. The other holders of a management action are told in private, on Signal,
  WhatsApp or Telegram, or where they claimed their own first account. Whoever has only Discord, Instagram or a
  passkey is told nowhere, and the log says that somebody was not.

## In the portal

The portal shows a link code, takes one, and shows both holders the open request. It is the
same link service that a private chat uses.

- **A side is given for the account the session was opened with**, with fresh proof. An
  [administrator](../web/sign-in.md#fresh-proof)'s passkey or second factor stands for any
  account of theirs instead.
- An account is shown by its platform and its label, or by the last four digits of a phone
  without one: enough to recognise one's own, and nothing to reach somebody else by. A label
  that spells an identifier, or has enough digits to be a number, is not shown.
- A code is shown to whoever asked for it, and shown again when the same operation is sent
  again, until it lapses or is used. Nora keeps only what recognises it: the code is worked
  out from the operation and a key that is not in the database.
- An account says what may be done with it and, where it cannot be linked, why: this kind
  never is, sign in with it, or give a second factor. An instance without that key makes
  no codes, and says so there.
- A request shows whose identity remains and what ends with the other.
- **Whoever waits is told.** Both holders, and nobody who merely sees one of them, get a
  [change notice](../api/conventions.md#live-changes) when the request is opened, approved,
  refused or carried out. One that lapses sends none: it says until when it stands.
- A code that lapsed, was used or was never made is refused in the same words, and so is one
  whose account changed hands. Only its own identity is told that it is their own.
- **What is owed in a private chat is recorded**: that a code was brought, to both accounts,
  and that the link is done. The portal's [door](../api/callers.md#two-doors-one-api) records it,
  and the Nora that holds the account sends it. It says whose identity would remain and
  nothing that approves. Signal and WhatsApp holders are told; a
  Discord or Telegram account has no private delivery yet, so its holder sees the request in
  the portal alone. A message waits while its platform is away. It is sent again only when the
  platform says it took nothing, for a rate limit or a connection that is down; one that timed
  out may have arrived and is not.
- **What can never be carried out is closed**, so nobody is shown two approvals that wait
  for nothing. Approvals Nora could not carry out while something was away are carried out
  once it is back, unless the request lapsed first.

## Proof differs by platform, the contract does not

Each platform proves control its own way: a private exchange with the exact account
where Nora can hold one, or provider login on Discord and Telegram. A [first account](#the-first-account) is
proved by its private message on every platform. The proof
records which exact account, which identifier and which authenticated surface
carried it. A platform with neither a provider login nor private delivery to the
exact account cannot link; it is unavailable, never approximated.

## One request, one published result

The link service owns the pending request. At commitment it revalidates account
control, current ownership, identity state, both approvals and the caller's
authority, then publishes the binding, alias and grants together.

- Conflicting requests cannot move one account between identities.
- Repeating a completed request returns its recorded result. Reusing a request
  identity for a different effect is a conflict, not a retry.
- Each step ends in one of the API's [operation
  outcomes](../api/conventions.md#operations); one whose ownership moved after approval is
  rejected. Part-committed work is never reported complete, and access depending on the unfinished remainder stays blocked.

## After a link

When both accounts already had identities, linking unifies ownership under the
approved survivor. The retired id stays resolvable to the survivor as a
**canonical alias**, an id redirect. History keeps its original author ids.

- Each side's grants and restrictions carry to the survivor inside the scopes
  they were granted in, with their provenance. Deny always wins, and neither side's
  union widens a scope.
- Linking copies no transcript, merges no unit and exposes no other unit's
  understanding. Every read stays behind its original unit boundary.
- Account-bound sessions cannot keep acting as a retired subject.

## Unlinking

The authenticated holder of an exact account can unlink it. An account that a link brought
in can also be unlinked from an account the surviving identity held before that link, so a
borrowed phone cannot join a stranger to it for good. An account brought in has no such power
over the accounts that were there before it. Instance
authority can suspend an identity but never asserts or removes ownership. Unlinking
detaches the binding and revokes the sessions and access that binding carried, those opened
by a passkey added through it included, also while the sign-in service is away. The
alias and historical authors remain, no earlier permission state is restored, and
no data is split. Splitting history is a separate, explicitly scoped operation.

While an unlinked account is still in a room, also one whose claim was undone, that room's
[member list](registration.md#roster-synchronisation) stops: it stays as last taken until the
account is linked again or leaves.

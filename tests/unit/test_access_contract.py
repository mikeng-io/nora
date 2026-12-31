"""The access contract in the domain: vocabulary, validator, evaluator, role listings
and the conformance set every backend will run."""

from __future__ import annotations

import ast
import itertools
import sys
from collections import Counter
from pathlib import Path

import pytest

from nora.domain import access_contract
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Admin,
    Anyone,
    Effect,
    Identity,
    Misfit,
    MisfitKind,
    PrivateConversationUser,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    RoleListing,
    RoomUser,
    SourceKind,
    Statement,
    StatementRefusal,
    StatementsByPlace,
    Verdict,
    derived_from,
    evaluate,
    expand,
    fit_role_listings,
    refusal,
)
from nora.domain.resource_registry import INSTANCE
from nora.testing.access_conformance import (
    DESIGN_GROUPS,
    ID_A,
    ID_B,
    NOWHERE,
    R2,
    R3,
    REFUSAL_CASES,
    RU,
    S2,
    TREE,
    U2,
    VERDICT_CASES,
    CaseGroup,
    R,
    RefusalCase,
    RegistryDescription,
    S,
    U,
    VerdictCase,
    allow,
    ask,
    deny,
    direct_room,
    tree,
)

YES, NO = Verdict.ALLOWED, Verdict.DENIED
LEVELS = (INSTANCE, U, S, R)
NO_PRIMARY = tree(primary=None)
ABOVE = ResourceAddress(ResourceKind.INSTANCE, "above")


def _retiring(registry: RegistryDescription, *retired: ResourceAddress) -> RegistryDescription:
    return RegistryDescription(
        tuple(RegisteredResource(r.address, r.parent, r.address in retired)
              for r in registry.resources),
        registry.primary,
    )


def test_the_vocabulary_is_closed() -> None:
    assert {k.value for k in ResourceKind} == {
        "instance", "unit", "space", "group_room", "direct_room"}
    assert {a.value for a in Action} == {
        "speak", "view", "direct", "manage_members", "manage_grants", "manage_rooms",
        "manage_settings", "manage_credentials", "delegate"}
    assert {e.value for e in Effect} == {"allow", "deny"}
    assert list(Anyone) == [ANYONE]
    assert {s.value for s in SourceKind} == {"authored", "derived"}
    assert allow(ID_A, Action.SPEAK, R).source.kind is SourceKind.AUTHORED
    assert derived_from("roster-1").roster == "roster-1"
    with pytest.raises(ValueError, match="names its roster"):
        derived_from(" ")
    with pytest.raises(ValueError):
        derived_from("authored")
    source = Path(access_contract.__file__).read_text(encoding="utf-8")
    imported = {
        name
        for node in ast.walk(ast.parse(source))
        for name in (
            [a.name for a in node.names] if isinstance(node, ast.Import)
            else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        )
    }
    outside = {
        m for m in imported
        if m.split(".")[0] not in sys.stdlib_module_names and not m.startswith("nora.domain")
        and m != "__future__"
    }
    assert imported and not outside


@pytest.mark.parametrize(
    ("statement", "registry", "expected"),
    [
        (deny(ANYONE, Action.SPEAK, S), TREE, StatementRefusal.ANYONE_DENIED),
        (allow(ANYONE, Action.DIRECT, U), TREE, StatementRefusal.ANYONE_DIRECT),
        (allow(ANYONE, Action.MANAGE_MEMBERS, R), TREE, StatementRefusal.ANYONE_MANAGEMENT),
        (allow(ANYONE, Action.DELEGATE, INSTANCE), TREE, StatementRefusal.ANYONE_MANAGEMENT),
        (allow(ID_A, Action.DIRECT, INSTANCE), TREE,
         StatementRefusal.DIRECT_ALLOWED_OFF_PRIMARY_UNIT),
        (allow(ID_A, Action.DIRECT, U2), TREE, StatementRefusal.DIRECT_ALLOWED_OFF_PRIMARY_UNIT),
        (allow(ID_A, Action.DIRECT, R), TREE, StatementRefusal.DIRECT_ALLOWED_OFF_PRIMARY_UNIT),
        (allow(ID_A, Action.DIRECT, U), NO_PRIMARY,
         StatementRefusal.DIRECT_ALLOWED_OFF_PRIMARY_UNIT),
        (deny(ID_A, Action.DIRECT, S), TREE,
         StatementRefusal.DIRECT_DENIED_OFF_PRIMARY_UNIT_OR_INSTANCE),
        (deny(ID_A, Action.DIRECT, U2), TREE,
         StatementRefusal.DIRECT_DENIED_OFF_PRIMARY_UNIT_OR_INSTANCE),
        (deny(ID_A, Action.DIRECT, INSTANCE), NO_PRIMARY,
         StatementRefusal.DIRECT_DENIED_OFF_PRIMARY_UNIT_OR_INSTANCE),
        (allow(ID_A, Action.SPEAK, direct_room(ID_A)), TREE, StatementRefusal.NAMES_DIRECT_ROOM),
        (deny(ID_B, Action.VIEW, direct_room(ID_A)), TREE, StatementRefusal.NAMES_DIRECT_ROOM),
        (allow(ID_A, Action.SPEAK, NOWHERE), TREE, StatementRefusal.UNREGISTERED_RESOURCE),
    ],
)
def test_ill_formed_statements_are_refused(
    statement: Statement, registry: RegistryDescription, expected: StatementRefusal
) -> None:
    assert refusal(statement, registry) is expected


@pytest.mark.parametrize(
    "statement",
    [
        *(allow(ANYONE, a, level) for a in (Action.SPEAK, Action.VIEW) for level in LEVELS),
        *(Statement(ID_A, a, level, e)
          for a in (Action.SPEAK, Action.VIEW, Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS,
                    Action.DELEGATE)
          for level in (*LEVELS, RU)
          for e in Effect),
        allow(ID_A, Action.DIRECT, U),
        deny(ID_A, Action.DIRECT, U),
        deny(ID_A, Action.DIRECT, INSTANCE),
        *(Statement(ID_A, a, INSTANCE, e)
          for a in (Action.MANAGE_SETTINGS, Action.MANAGE_CREDENTIALS) for e in Effect),
        Statement(ID_A, Action.SPEAK, S, Effect.ALLOW, derived_from("discord:roster")),
    ],
)
def test_each_legal_statement_form_is_accepted(statement: Statement) -> None:
    assert refusal(statement, TREE) is None
    assert refusal(statement, _retiring(TREE, statement.resource)) is None


REACH = [
    ("deny by default", (), ask(ID_A, Action.SPEAK, R), TREE, NO),
    ("an instance allow reaches a room in a space", (allow(ID_A, Action.SPEAK, INSTANCE),),
     ask(ID_A, Action.SPEAK, R), TREE, YES),
    ("a unit allow reaches its own room", (allow(ID_A, Action.VIEW, U),),
     ask(ID_A, Action.VIEW, RU), TREE, YES),
    ("a unit allow reaches its space", (allow(ID_A, Action.VIEW, U),),
     ask(ID_A, Action.VIEW, S), TREE, YES),
    ("a unit allow misses a sibling unit", (allow(ID_A, Action.SPEAK, U),),
     ask(ID_A, Action.SPEAK, R3), TREE, NO),
    ("a space allow misses a sibling space", (allow(ID_A, Action.SPEAK, S),),
     ask(ID_A, Action.SPEAK, R2), TREE, NO),
    ("a space allow misses the unit's own room", (allow(ID_A, Action.SPEAK, S),),
     ask(ID_A, Action.SPEAK, RU), TREE, NO),
    ("a room allow never reaches up", (allow(ID_A, Action.SPEAK, R),),
     ask(ID_A, Action.SPEAK, S), TREE, NO),
    ("a space deny misses a sibling space",
     (allow(ID_A, Action.SPEAK, INSTANCE), deny(ID_A, Action.SPEAK, S2)),
     ask(ID_A, Action.SPEAK, R), TREE, YES),
    ("a deny is limited to its action",
     (allow(ID_A, Action.VIEW, INSTANCE), deny(ID_A, Action.SPEAK, INSTANCE)),
     ask(ID_A, Action.VIEW, R), TREE, YES),
    ("a statement on a retired space matches nothing", (allow(ID_A, Action.SPEAK, S),),
     ask(ID_A, Action.SPEAK, R), _retiring(TREE, S), NO),
    ("a deny on a retired space matches nothing",
     (allow(ID_A, Action.SPEAK, INSTANCE), deny(ID_A, Action.SPEAK, S)),
     ask(ID_A, Action.SPEAK, R), _retiring(TREE, S), YES),
    ("direct on a retired primary unit matches nothing", (allow(ID_A, Action.DIRECT, U),),
     ask(ID_A, Action.SPEAK, direct_room(ID_A)), _retiring(TREE, U), NO),
    ("a deny of direct on a retired instance matches nothing",
     (allow(ID_A, Action.DIRECT, U), deny(ID_A, Action.DIRECT, INSTANCE)),
     ask(ID_A, Action.DIRECT, U), _retiring(TREE, INSTANCE), YES),
    ("a retired room is denied whatever the instance allows",
     (allow(ID_A, Action.SPEAK, INSTANCE),), ask(ID_A, Action.SPEAK, R), _retiring(TREE, R), NO),
    ("a never-registered room is denied whatever the instance allows",
     (allow(ID_A, Action.SPEAK, INSTANCE), allow(ANYONE, Action.SPEAK, INSTANCE)),
     ask(ID_A, Action.SPEAK, NOWHERE), TREE, NO),
]


@pytest.mark.parametrize(
    ("statements", "question", "registry", "expected"),
    [case[1:] for case in REACH], ids=[case[0] for case in REACH],
)
def test_statements_reach_down_and_never_sideways(
    statements: tuple[Statement, ...], question: Question,
    registry: RegistryDescription, expected: Verdict,
) -> None:
    assert evaluate(question, statements, registry) is expected


S1 = ResourceAddress(ResourceKind.SPACE, "s1")


def _with(*resources: RegisteredResource, primary: ResourceAddress | None = U
          ) -> RegistryDescription:
    return RegistryDescription(resources, primary)


BROKEN = [
    ("a room under a missing space, with an instance deny",
     (allow(ID_A, Action.SPEAK, R), deny(ID_A, Action.SPEAK, INSTANCE)), ask(ID_A, Action.SPEAK, R),
     _with(RegisteredResource(INSTANCE, None), RegisteredResource(R, S))),
    ("a room under a missing space, with no deny", (allow(ID_A, Action.SPEAK, R),),
     ask(ID_A, Action.SPEAK, R),
     _with(RegisteredResource(INSTANCE, None), RegisteredResource(R, S))),
    ("a parent cycle between two spaces", (allow(ID_A, Action.SPEAK, S2),),
     ask(ID_A, Action.SPEAK, S1),
     _with(RegisteredResource(INSTANCE, None), RegisteredResource(S1, S2),
           RegisteredResource(S2, S1))),
    ("a primary unit that is its own parent", (allow(ID_A, Action.DIRECT, U),),
     ask(ID_A, Action.DIRECT, U),
     _with(RegisteredResource(INSTANCE, None), RegisteredResource(U, U))),
    ("an orphan room", (allow(ID_A, Action.SPEAK, R),), ask(ID_A, Action.SPEAK, R),
     _with(RegisteredResource(INSTANCE, None), RegisteredResource(R, None))),
    ("an instance that has a parent", (allow(ID_A, Action.SPEAK, INSTANCE),),
     ask(ID_A, Action.SPEAK, R),
     _with(*(r for r in TREE.resources if r.address != INSTANCE),
           RegisteredResource(INSTANCE, ABOVE), RegisteredResource(ABOVE, None))),
    ("direct on a primary unit whose instance is missing",
     (allow(ID_A, Action.DIRECT, U), deny(ID_A, Action.DIRECT, INSTANCE)),
     ask(ID_A, Action.DIRECT, U),
     _with(RegisteredResource(U, INSTANCE))),
    ("a direct room under a primary unit whose instance is missing",
     (allow(ID_A, Action.DIRECT, U), deny(ID_A, Action.DIRECT, INSTANCE)),
     ask(ID_A, Action.SPEAK, direct_room(ID_A)),
     _with(RegisteredResource(U, INSTANCE), RegisteredResource(direct_room(ID_A), U))),
]


@pytest.mark.parametrize(
    ("statements", "question", "registry"),
    [case[1:] for case in BROKEN], ids=[case[0] for case in BROKEN],
)
def test_a_broken_lineage_fails_closed(
    statements: tuple[Statement, ...], question: Question, registry: RegistryDescription
) -> None:
    assert evaluate(question, statements, registry) is NO


@pytest.mark.parametrize(
    ("action", "allow_at", "deny_at"),
    [(a, x, y) for a in (Action.SPEAK, Action.MANAGE_GRANTS)
     for x, y in itertools.product(LEVELS, LEVELS)],
)
def test_deny_wins_at_every_level_pair(
    action: Action, allow_at: ResourceAddress, deny_at: ResourceAddress
) -> None:
    granted = (allow(ID_A, action, allow_at),)
    question = ask(ID_A, action, R)
    assert evaluate(question, granted, TREE) is YES
    assert evaluate(question, (*granted, deny(ID_A, action, deny_at)), TREE) is NO


def test_anyone_is_bounded() -> None:
    everyone = (allow(ANYONE, Action.SPEAK, S),)
    assert evaluate(ask(None, Action.SPEAK, R), everyone, TREE) is YES
    assert evaluate(ask(ID_B, Action.SPEAK, R), everyone, TREE) is YES
    assert evaluate(ask(None, Action.SPEAK, R), (allow(ID_A, Action.SPEAK, S),), TREE) is NO
    assert evaluate(ask(ID_B, Action.SPEAK, R),
                    (*everyone, deny(ID_B, Action.SPEAK, R)), TREE) is NO
    assert evaluate(ask(ID_A, Action.SPEAK, R),
                    (*everyone, deny(ID_B, Action.SPEAK, R)), TREE) is YES
    # Forms the validator refuses still give *anyone* nothing at evaluation.
    ill_formed = (allow(ANYONE, Action.DIRECT, U), allow(ANYONE, Action.MANAGE_GRANTS, INSTANCE))
    assert evaluate(ask(ID_A, Action.DIRECT, U), ill_formed, TREE) is NO
    assert evaluate(ask(ID_A, Action.SPEAK, direct_room(ID_A)), ill_formed, TREE) is NO
    assert evaluate(ask(ID_A, Action.MANAGE_GRANTS, R), ill_formed, TREE) is NO


def test_a_suspended_identity_is_refused_first() -> None:
    held = (allow(ID_A, Action.SPEAK, INSTANCE), allow(ANYONE, Action.SPEAK, INSTANCE),
            allow(ID_A, Action.DIRECT, U))
    for action, resource in ((Action.SPEAK, R), (Action.DIRECT, U),
                             (Action.SPEAK, direct_room(ID_A))):
        active = Question(sender=ID_A, suspended=False, action=action, resource=resource)
        suspended = Question(sender=ID_A, suspended=True, action=action, resource=resource)
        assert evaluate(active, held, TREE) is YES
        assert evaluate(suspended, held, TREE) is NO
    with pytest.raises(ValueError, match="resolved identity"):
        Question(sender=None, suspended=True, action=Action.SPEAK, resource=R)


def test_a_direct_room_is_sealed() -> None:
    own = direct_room(ID_A)
    direct = (allow(ID_A, Action.DIRECT, U),)
    tree_wide = tuple(
        allow(i, a, level) for i in (ID_A, ID_B, ANYONE) for level in (INSTANCE, U)
        for a in (Action.SPEAK, Action.VIEW, Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS,
                  Action.DELEGATE)
    )
    for action in (Action.SPEAK, Action.VIEW):
        assert evaluate(ask(ID_A, action, own), direct, TREE) is YES
        assert evaluate(ask(ID_A, action, own), tree_wide, TREE) is NO
        assert evaluate(ask(ID_B, action, own), (*direct, *tree_wide), TREE) is NO
    named = (allow(ID_B, Action.SPEAK, own),)
    assert evaluate(ask(ID_B, Action.SPEAK, own), named, TREE) is NO
    for action in (Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.DELEGATE):
        assert evaluate(ask(ID_A, action, own), (*direct, *tree_wide), TREE) is NO
    assert evaluate(ask(ID_A, Action.SPEAK, own),
                    (*direct, deny(ID_A, Action.DIRECT, INSTANCE)), TREE) is NO
    assert evaluate(ask(ID_A, Action.DIRECT, U),
                    (*direct, deny(ID_A, Action.DIRECT, INSTANCE)), TREE) is NO
    assert evaluate(ask(ID_A, Action.SPEAK, own),
                    (*direct, deny(ID_A, Action.SPEAK, INSTANCE)), TREE) is YES
    assert evaluate(ask(ID_A, Action.SPEAK, RU), direct, TREE) is NO
    assert evaluate(ask(ID_A, Action.DIRECT, U), (allow(ID_A, Action.SPEAK, U),), TREE) is NO
    under_affiliate = RegistryDescription(
        (*tree().resources, RegisteredResource(own, U2)), U)
    for action in (Action.SPEAK, Action.VIEW):
        assert evaluate(ask(ID_A, action, own), direct, under_affiliate) is NO


def _allows(
    subject: Identity | Anyone, resource: ResourceAddress, *actions: Action
) -> set[Statement]:
    return {Statement(subject, a, resource, Effect.ALLOW) for a in actions}


ADMIN_INSTANCE = (Action.SPEAK, Action.VIEW, Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS,
                  Action.DELEGATE)


@pytest.mark.parametrize(
    ("listing", "registry", "statements"),
    [
        (RoomUser(ID_A, R), TREE, _allows(ID_A, R, Action.SPEAK, Action.VIEW)),
        (RoomUser(ANYONE, S), TREE, _allows(ANYONE, S, Action.SPEAK, Action.VIEW)),
        (PrivateConversationUser(ID_A), TREE, _allows(ID_A, U, Action.DIRECT)),
        (Admin(ID_A), TREE,
         _allows(ID_A, INSTANCE, *ADMIN_INSTANCE) | _allows(ID_A, U, Action.DIRECT)),
        (PrivateConversationUser(ID_A), NO_PRIMARY, set()),
        (Admin(ID_A), NO_PRIMARY, _allows(ID_A, INSTANCE, *ADMIN_INSTANCE)),
        (RoomUser(ID_A, S), NO_PRIMARY, _allows(ID_A, S, Action.SPEAK, Action.VIEW)),
    ],
)
def test_role_listings_expand_to_the_table(
    listing: RoomUser | PrivateConversationUser | Admin,
    registry: RegistryDescription, statements: set[Statement],
) -> None:
    expansion = expand([listing], registry)
    assert expansion.statements == statements
    gives_direct = not isinstance(listing, RoomUser)
    no_private = registry.primary_unit() is None and gives_direct
    assert expansion.without_private_conversation == ({listing} if no_private else set())
    with pytest.raises(ValueError, match="group room or a space"):
        RoomUser(ID_A, U)


def test_exact_fit_round_trips_and_names_misfits() -> None:
    listings: set[RoleListing] = {
        RoomUser(ID_A, S), RoomUser(ANYONE, R), RoomUser(ID_B, R2),
        PrivateConversationUser(ID_B), Admin(ID_A)}
    statements = expand(listings, TREE).statements
    assert fit_role_listings(statements, TREE).listings == listings
    assert fit_role_listings(statements, TREE).misfits == ()
    assert fit_role_listings(expand([Admin(ID_A), PrivateConversationUser(ID_A)], TREE)
                             .statements, TREE).listings == {Admin(ID_A)}
    assert fit_role_listings((), TREE).listings == frozenset()

    denied = deny(ID_B, Action.SPEAK, R)
    derived = Statement(ID_B, Action.VIEW, S, Effect.ALLOW, derived_from("roster-1"))
    partial_room = allow(ID_B, Action.SPEAK, S2)
    partial_admin = allow(ID_B, Action.MANAGE_GRANTS, INSTANCE)
    extra = allow(ID_B, Action.SPEAK, U)
    fit = fit_role_listings(
        {*statements, denied, derived, partial_room, partial_admin, extra}, TREE)
    assert fit.listings == frozenset()
    assert set(fit.misfits) == {
        Misfit(MisfitKind.DENY, frozenset({denied})),
        Misfit(MisfitKind.DERIVED_STATEMENT, frozenset({derived})),
        Misfit(MisfitKind.PARTIAL_LISTING, frozenset({partial_room})),
        Misfit(MisfitKind.PARTIAL_LISTING, frozenset({partial_admin})),
        Misfit(MisfitKind.EXTRA_STATEMENT, frozenset({extra})),
    }
    admin_without_direct = expand([Admin(ID_A)], TREE).statements - {allow(ID_A, Action.DIRECT, U)}
    assert fit_role_listings(admin_without_direct, TREE).misfits == (
        Misfit(MisfitKind.PARTIAL_LISTING, frozenset(admin_without_direct)),)

    nowhere_space = ResourceAddress(ResourceKind.SPACE, "never-registered")
    for subject, resource in itertools.product((ID_A, ANYONE), (NOWHERE, nowhere_space)):
        unregistered = _allows(subject, resource, Action.SPEAK, Action.VIEW)
        fit = fit_role_listings(unregistered, TREE)
        assert fit.listings == frozenset(), (subject, resource)
        assert set(fit.misfits) == {
            Misfit(MisfitKind.EXTRA_STATEMENT, frozenset({s})) for s in unregistered}


def test_exact_fit_names_an_admin_without_private_conversation() -> None:
    instance_only = _allows(ID_A, INSTANCE, *ADMIN_INSTANCE)
    fit = fit_role_listings(instance_only, NO_PRIMARY)
    assert fit.misfits == ()
    assert fit.listings == {Admin(ID_A)}
    assert fit.without_private_conversation == {Admin(ID_A)}
    assert fit_role_listings(expand([Admin(ID_A)], TREE).statements, TREE
                             ).without_private_conversation == frozenset()


def test_identifiers_are_trimmed() -> None:
    with pytest.raises(ValueError, match="trimmed id"):
        Identity(" id-a ")
    with pytest.raises(ValueError, match="trimmed key"):
        ResourceAddress(ResourceKind.GROUP_ROOM, " id-a ")


def _case_id(case: VerdictCase | RefusalCase) -> str:
    return f"{case.group.name}:{case.name}"


@pytest.mark.parametrize("case", [*VERDICT_CASES, *REFUSAL_CASES], ids=_case_id)
def test_the_conformance_cases_pass_on_the_domain_evaluator(
    case: VerdictCase | RefusalCase,
) -> None:
    if isinstance(case, RefusalCase):
        assert refusal(case.statement, case.registry) is case.expected
        return
    held = expand(case.listings, case.registry).statements | set(case.statements)
    assert [s for s in held if refusal(s, case.registry) is not None] == []
    assert evaluate(case.question, held, case.registry) is case.expected


def test_statements_kept_by_place_answer_as_all_of_them_do() -> None:
    kept, asked = [], 0
    for case in VERDICT_CASES:
        held = expand(case.listings, case.registry).statements | set(case.statements)
        by_place = StatementsByPlace(held)
        for sender, action, one in itertools.product(
                (None, ID_A, ID_B), Action, case.registry.registered()):
            question = Question(sender, False, action, one.address)
            asked += 1
            if evaluate(question, by_place, case.registry) is not evaluate(
                    question, held, case.registry):
                kept.append((case.name, question))
    assert asked > 10_000 and not kept


def test_the_conformance_set_covers_the_design_and_the_proof() -> None:
    proof = Counter(c.group for c in VERDICT_CASES
                    if c.group not in DESIGN_GROUPS | {CaseGroup.BROKEN_LINEAGE})
    assert proof[CaseGroup.PROOF_P1] >= 12
    assert proof[CaseGroup.PROOF_P2] >= 32
    assert proof[CaseGroup.PROOF_P3] >= 7
    assert proof[CaseGroup.PROOF_P5] >= 5
    assert proof[CaseGroup.PROOF_P6] >= 5
    assert sum(proof.values()) >= 61
    assert {r.expected for r in REFUSAL_CASES if r.group is CaseGroup.PROOF_P5} == {
        StatementRefusal.ANYONE_MANAGEMENT, StatementRefusal.ANYONE_DENIED}

    def verdicts(group: CaseGroup, kind: type | None = None) -> set[Verdict]:
        return {c.expected for c in VERDICT_CASES if c.group is group and (
            kind is None or any(isinstance(item, kind) for item in c.listings))}

    for kind in (RoomUser, PrivateConversationUser, Admin):
        assert verdicts(CaseGroup.ROLE_LISTING, kind) == {YES, NO}, kind
    assert {c.expected for c in VERDICT_CASES if c.group is CaseGroup.ROLE_LISTING
            and any(isinstance(i, RoomUser) and i.subject is ANYONE for i in c.listings)
            } == {YES, NO}
    assert verdicts(CaseGroup.UNRESOLVED_SENDER) == {YES, NO}
    assert verdicts(CaseGroup.DIRECT_ROOM) == {YES, NO}
    assert verdicts(CaseGroup.UNREGISTERED_ADDRESS) == {NO}
    assert verdicts(CaseGroup.BROKEN_LINEAGE) == {NO}
    assert len([c for c in VERDICT_CASES if c.group is CaseGroup.BROKEN_LINEAGE]) >= 5
    assert any(r.group is CaseGroup.UNREGISTERED_ADDRESS
               and r.expected is StatementRefusal.UNREGISTERED_RESOURCE for r in REFUSAL_CASES)
    for group in DESIGN_GROUPS:
        cases = [c for c in VERDICT_CASES if c.group is group]
        refused = [r for r in REFUSAL_CASES if r.group is group]
        assert len(cases) + len(refused) >= 2, group

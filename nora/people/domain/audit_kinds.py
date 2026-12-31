"""What people do about who they are, as kinds of the audit log. What begins with `sign_in.` is its
person's own: it is told to them alone."""

from __future__ import annotations

from nora.domain.audit_log import OWN_SIGN_INS, AuditKind

#: OCSF's Authorize Session, assigning privileges: the client acts for the person from here on.
CLIENT_APPROVED = AuditKind(f"{OWN_SIGN_INS}client_approved", {
    "en": "Allowed an app to act for them", "zh-Hant-HK": "准許應用程式代為行事",
    "zh-Hans": "允许应用代为行事"}, (3003, 1), of="client")

#: OCSF's API Activity, any other: what an outside model did in the person's name.
CLIENT_USED = AuditKind(f"{OWN_SIGN_INS}client_used", {
    "en": "An app they allowed did something for them",
    "zh-Hant-HK": "獲准的應用程式代為做了一件事",
    "zh-Hans": "获准的应用代为做了一件事"}, (6003, 99), of="operation")

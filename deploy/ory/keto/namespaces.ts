// Managed identity policy for Keto v26.2.0. Computed permits are authoritative
// in strict mode; writers use grant_<permit> and deny_<permit> relations.
// Nora validates the single parent and resource containment before writing.
import { Namespace, Context } from "@ory/keto-namespace-types"

class Identity implements Namespace {}

// Nothing is written here. Keto deletes an entry that names a namespace only while it is declared, and
// an install from before the instance has one for each unit until its first publish.
class Workspace implements Namespace {}

class Instance implements Namespace {
  related: {
    grant_speak: Identity[]
    grant_view: Identity[]
    grant_manage_members: Identity[]
    grant_manage_grants: Identity[]
    grant_manage_rooms: Identity[]
    grant_manage_settings: Identity[]
    grant_manage_credentials: Identity[]
    grant_delegate: Identity[]
    deny_speak: Identity[]
    deny_view: Identity[]
    deny_manage_members: Identity[]
    deny_manage_grants: Identity[]
    deny_manage_rooms: Identity[]
    deny_manage_settings: Identity[]
    deny_manage_credentials: Identity[]
    deny_delegate: Identity[]
    deny_direct: Identity[]
  }

  permits = {
    blocked_speak: (ctx: Context) =>
      this.related.deny_speak.includes(ctx.subject),

    speak: (ctx: Context) =>
      !this.permits.blocked_speak(ctx) &&
      this.related.grant_speak.includes(ctx.subject),

    blocked_view: (ctx: Context) =>
      this.related.deny_view.includes(ctx.subject),

    view: (ctx: Context) =>
      !this.permits.blocked_view(ctx) &&
      this.related.grant_view.includes(ctx.subject),

    blocked_manage_members: (ctx: Context) =>
      this.related.deny_manage_members.includes(ctx.subject),

    manage_members: (ctx: Context) =>
      !this.permits.blocked_manage_members(ctx) &&
      this.related.grant_manage_members.includes(ctx.subject),

    blocked_manage_grants: (ctx: Context) =>
      this.related.deny_manage_grants.includes(ctx.subject),

    manage_grants: (ctx: Context) =>
      !this.permits.blocked_manage_grants(ctx) &&
      this.related.grant_manage_grants.includes(ctx.subject),

    blocked_manage_rooms: (ctx: Context) =>
      this.related.deny_manage_rooms.includes(ctx.subject),

    manage_rooms: (ctx: Context) =>
      !this.permits.blocked_manage_rooms(ctx) &&
      this.related.grant_manage_rooms.includes(ctx.subject),

    blocked_manage_settings: (ctx: Context) =>
      this.related.deny_manage_settings.includes(ctx.subject),

    manage_settings: (ctx: Context) =>
      !this.permits.blocked_manage_settings(ctx) &&
      this.related.grant_manage_settings.includes(ctx.subject),

    blocked_manage_credentials: (ctx: Context) =>
      this.related.deny_manage_credentials.includes(ctx.subject),

    manage_credentials: (ctx: Context) =>
      !this.permits.blocked_manage_credentials(ctx) &&
      this.related.grant_manage_credentials.includes(ctx.subject),

    blocked_delegate: (ctx: Context) =>
      this.related.deny_delegate.includes(ctx.subject),

    delegate: (ctx: Context) =>
      !this.permits.blocked_delegate(ctx) &&
      this.related.grant_delegate.includes(ctx.subject),

  }
}

class Unit implements Namespace {
  related: {
    instance: Instance[]
    grant_speak: Identity[]
    grant_view: Identity[]
    grant_manage_members: Identity[]
    grant_manage_grants: Identity[]
    grant_manage_rooms: Identity[]
    grant_delegate: Identity[]
    grant_direct: Identity[]
    deny_speak: Identity[]
    deny_view: Identity[]
    deny_manage_members: Identity[]
    deny_manage_grants: Identity[]
    deny_manage_rooms: Identity[]
    deny_delegate: Identity[]
    deny_direct: Identity[]
  }

  permits = {
    blocked_speak: (ctx: Context) =>
      this.related.deny_speak.includes(ctx.subject) ||
      this.related.instance.traverse((i) => i.permits.blocked_speak(ctx)),

    speak: (ctx: Context) =>
      !this.permits.blocked_speak(ctx) &&
      (this.related.grant_speak.includes(ctx.subject) ||
        this.related.instance.traverse((i) => i.permits.speak(ctx))),

    blocked_view: (ctx: Context) =>
      this.related.deny_view.includes(ctx.subject) ||
      this.related.instance.traverse((i) => i.permits.blocked_view(ctx)),

    view: (ctx: Context) =>
      !this.permits.blocked_view(ctx) &&
      (this.related.grant_view.includes(ctx.subject) ||
        this.related.instance.traverse((i) => i.permits.view(ctx))),

    blocked_manage_members: (ctx: Context) =>
      this.related.deny_manage_members.includes(ctx.subject) ||
      this.related.instance.traverse((i) => i.permits.blocked_manage_members(ctx)),

    manage_members: (ctx: Context) =>
      !this.permits.blocked_manage_members(ctx) &&
      (this.related.grant_manage_members.includes(ctx.subject) ||
        this.related.instance.traverse((i) => i.permits.manage_members(ctx))),

    blocked_manage_grants: (ctx: Context) =>
      this.related.deny_manage_grants.includes(ctx.subject) ||
      this.related.instance.traverse((i) => i.permits.blocked_manage_grants(ctx)),

    manage_grants: (ctx: Context) =>
      !this.permits.blocked_manage_grants(ctx) &&
      (this.related.grant_manage_grants.includes(ctx.subject) ||
        this.related.instance.traverse((i) => i.permits.manage_grants(ctx))),

    blocked_manage_rooms: (ctx: Context) =>
      this.related.deny_manage_rooms.includes(ctx.subject) ||
      this.related.instance.traverse((i) => i.permits.blocked_manage_rooms(ctx)),

    manage_rooms: (ctx: Context) =>
      !this.permits.blocked_manage_rooms(ctx) &&
      (this.related.grant_manage_rooms.includes(ctx.subject) ||
        this.related.instance.traverse((i) => i.permits.manage_rooms(ctx))),

    blocked_delegate: (ctx: Context) =>
      this.related.deny_delegate.includes(ctx.subject) ||
      this.related.instance.traverse((i) => i.permits.blocked_delegate(ctx)),

    delegate: (ctx: Context) =>
      !this.permits.blocked_delegate(ctx) &&
      (this.related.grant_delegate.includes(ctx.subject) ||
        this.related.instance.traverse((i) => i.permits.delegate(ctx))),

    blocked_direct: (ctx: Context) =>
      this.related.deny_direct.includes(ctx.subject) ||
      this.related.instance.traverse((i) => i.related.deny_direct.includes(ctx.subject)),

    direct: (ctx: Context) =>
      !this.permits.blocked_direct(ctx) &&
      this.related.grant_direct.includes(ctx.subject),

  }
}

class Space implements Namespace {
  related: {
    unit: Unit[]
    grant_speak: Identity[]
    grant_view: Identity[]
    grant_manage_members: Identity[]
    grant_manage_grants: Identity[]
    grant_manage_rooms: Identity[]
    grant_delegate: Identity[]
    deny_speak: Identity[]
    deny_view: Identity[]
    deny_manage_members: Identity[]
    deny_manage_grants: Identity[]
    deny_manage_rooms: Identity[]
    deny_delegate: Identity[]
  }

  permits = {
    blocked_speak: (ctx: Context) =>
      this.related.deny_speak.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_speak(ctx)),

    speak: (ctx: Context) =>
      !this.permits.blocked_speak(ctx) &&
      (this.related.grant_speak.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.speak(ctx))),

    blocked_view: (ctx: Context) =>
      this.related.deny_view.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_view(ctx)),

    view: (ctx: Context) =>
      !this.permits.blocked_view(ctx) &&
      (this.related.grant_view.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.view(ctx))),

    blocked_manage_members: (ctx: Context) =>
      this.related.deny_manage_members.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_manage_members(ctx)),

    manage_members: (ctx: Context) =>
      !this.permits.blocked_manage_members(ctx) &&
      (this.related.grant_manage_members.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.manage_members(ctx))),

    blocked_manage_grants: (ctx: Context) =>
      this.related.deny_manage_grants.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_manage_grants(ctx)),

    manage_grants: (ctx: Context) =>
      !this.permits.blocked_manage_grants(ctx) &&
      (this.related.grant_manage_grants.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.manage_grants(ctx))),

    blocked_manage_rooms: (ctx: Context) =>
      this.related.deny_manage_rooms.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_manage_rooms(ctx)),

    manage_rooms: (ctx: Context) =>
      !this.permits.blocked_manage_rooms(ctx) &&
      (this.related.grant_manage_rooms.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.manage_rooms(ctx))),

    blocked_delegate: (ctx: Context) =>
      this.related.deny_delegate.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_delegate(ctx)),

    delegate: (ctx: Context) =>
      !this.permits.blocked_delegate(ctx) &&
      (this.related.grant_delegate.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.delegate(ctx))),

  }
}

class Room implements Namespace {
  related: {
    unit: Unit[]
    space: Space[]
    grant_speak: Identity[]
    grant_view: Identity[]
    grant_manage_members: Identity[]
    grant_manage_grants: Identity[]
    grant_manage_rooms: Identity[]
    grant_delegate: Identity[]
    deny_speak: Identity[]
    deny_view: Identity[]
    deny_manage_members: Identity[]
    deny_manage_grants: Identity[]
    deny_manage_rooms: Identity[]
    deny_delegate: Identity[]
  }

  permits = {
    blocked_speak: (ctx: Context) =>
      this.related.deny_speak.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_speak(ctx)) ||
      this.related.space.traverse((s) => s.permits.blocked_speak(ctx)),

    speak: (ctx: Context) =>
      !this.permits.blocked_speak(ctx) &&
      (this.related.grant_speak.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.speak(ctx)) ||
        this.related.space.traverse((s) => s.permits.speak(ctx))),

    blocked_view: (ctx: Context) =>
      this.related.deny_view.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_view(ctx)) ||
      this.related.space.traverse((s) => s.permits.blocked_view(ctx)),

    view: (ctx: Context) =>
      !this.permits.blocked_view(ctx) &&
      (this.related.grant_view.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.view(ctx)) ||
        this.related.space.traverse((s) => s.permits.view(ctx))),

    blocked_manage_members: (ctx: Context) =>
      this.related.deny_manage_members.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_manage_members(ctx)) ||
      this.related.space.traverse((s) => s.permits.blocked_manage_members(ctx)),

    manage_members: (ctx: Context) =>
      !this.permits.blocked_manage_members(ctx) &&
      (this.related.grant_manage_members.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.manage_members(ctx)) ||
        this.related.space.traverse((s) => s.permits.manage_members(ctx))),

    blocked_manage_grants: (ctx: Context) =>
      this.related.deny_manage_grants.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_manage_grants(ctx)) ||
      this.related.space.traverse((s) => s.permits.blocked_manage_grants(ctx)),

    manage_grants: (ctx: Context) =>
      !this.permits.blocked_manage_grants(ctx) &&
      (this.related.grant_manage_grants.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.manage_grants(ctx)) ||
        this.related.space.traverse((s) => s.permits.manage_grants(ctx))),

    blocked_manage_rooms: (ctx: Context) =>
      this.related.deny_manage_rooms.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_manage_rooms(ctx)) ||
      this.related.space.traverse((s) => s.permits.blocked_manage_rooms(ctx)),

    manage_rooms: (ctx: Context) =>
      !this.permits.blocked_manage_rooms(ctx) &&
      (this.related.grant_manage_rooms.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.manage_rooms(ctx)) ||
        this.related.space.traverse((s) => s.permits.manage_rooms(ctx))),

    blocked_delegate: (ctx: Context) =>
      this.related.deny_delegate.includes(ctx.subject) ||
      this.related.unit.traverse((u) => u.permits.blocked_delegate(ctx)) ||
      this.related.space.traverse((s) => s.permits.blocked_delegate(ctx)),

    delegate: (ctx: Context) =>
      !this.permits.blocked_delegate(ctx) &&
      (this.related.grant_delegate.includes(ctx.subject) ||
        this.related.unit.traverse((u) => u.permits.delegate(ctx)) ||
        this.related.space.traverse((s) => s.permits.delegate(ctx))),

  }
}

---
class: operations
subject: the pinned Ory Kratos, Keto and Hydra surfaces that managed identity and the issuer run against
owns: [Ory pinned surface]
links:
  - {to: docs/design/identity/identity.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
---

# Ory pinned surface

The managed identity backend runs against self-hosted Ory Kratos and Ory Keto. What
each owns, and why, is in the identity design; this file holds the pinned versions and
the API surface the integration uses.

## Installed release services

`[identity.managed] deploy_ory` defaults to false. With it enabled, the
installed wrapper adds the release's embedded Ory Compose definitions, checks
private credentials before pulling, and attaches the running Postgres container
to the Ory network under the `db` alias. It provisions the stores, applies both
migrations, requires healthy Kratos and Keto, then reconciles Nora. Postgres
keeps its normal network and continues serving throughout the network attach.

The internal `ory` network contains the provisioning and migration containers,
Kratos, Keto, `db`, `nora`, `presence`, `analytics` and, while it runs, the
[public API door](configuration.md#the-public-api-door). The Ory containers
join only that network, except a Kratos that
[signs people in with Discord](#signing-in-with-discord) and Keto, which
[the bridges' access list](#the-bridges-access-list) reads, and publish no ports.
Both portals and the other base services
stay outside it. Access to Kratos admin and Keto write is granted by network
membership. `kratos_admin_key_env` and `keto_key_env` remain the upgrade path
for authenticated gateways.

### The bridges' access list

With `backend = "managed"`, `bridge-projection` reads who may speak and write directly from
Keto's read listener and the account bindings in Postgres. It asks Nora nothing.

- **Keto.** The two share a second internal network, `keto-read`. Keto's write listener binds
  to the address that the name `keto-write` has on `ory`, so on `keto-read` only the read
  listener answers. The publisher is not on `ory` and reaches neither it nor Kratos.
- **Postgres.** It signs in as `nora_access_reader`, which may only `SELECT` from the six tables
  of people, accounts, former ids and holds, and from `first_account_door`, a view that tells it until when
  somebody waits for a [first account](../design/identity/linking.md#the-first-account) and which accounts were
  claimed. While that view cannot be read nobody new may claim one, and everybody else stays admitted. Provisioning makes the role when
  `NORA_ACCESS_READER_DB_PASSWORD` is set (URL-safe, like the others). It grants only on tables
  that exist, so on a fresh installation apply the release once more after Nora has first
  started, before the backend becomes `managed`.
  With `deploy_ory` on, the wrapper refuses a malformed password before it touches anything, and
  a missing one once the backend is `managed`.
- **Only the installed Keto.** The release gives the publisher neither the credential that
  `keto_key_env` names nor a network to a Keto of your own. With either, or with `managed` while
  `deploy_ory` is off, the list withholds everybody.
- **When either cannot be read,** the list withholds everybody at once, the publisher asks again
  every quarter of a second for five seconds and then with each tick, and the container turns
  unhealthy; see [the runbook](runbook.md#4e-the-platform-bridges-and-the-admission-projection).

### Databases and activation

The `kratos` and `keto` Postgres login roles each own their namesake database
and can only connect to their own application database. Provisioning keeps
`CONNECT` on `nora` for existing non-superuser login roles and leaves Nora's
superuser intact. This contains the Ory roles and makes the data portable.
Supply independent URL-safe passwords. Generate independent URL-safe Kratos
default, cookie and pagination secrets of at least 16 characters and a cipher
secret of exactly 32 characters.

[The backup guide](backup-and-upgrade.md) takes `nora`, `kratos`, `keto` and `hydra` together with the server's
roles. That file of roles contains password verifiers, so restrict who can read it. To move Kratos and Keto out, restore
their roles from the globals dump and their database dumps on the destination,
then set `ORY_KRATOS_DSN` and `ORY_KETO_DSN` in private credentials. Use
`postgres://` URLs with an explicit `sslmode` and a destination reachable
from the Ory network. The installed wrapper still provisions the local
stores. Validate both Ory surfaces against the destination before switching
the readers. The source databases remain available for recovery until the
operator retires them.

For first activation, enable `deploy_ory` while the identity backend is still
file, wait for Ory, rehearse and complete the approved handoff, bootstrap the
first admin, then switch the backend to managed. In the same change name the Life360
circles in `[presence] managed_circle_ids`, or the presence service refuses to start, and have
`NORA_PRESENCE_DIRECTORY_KEY` in `secret.toml`, or nobody is told who shares a circle. See the
[activation runbook](runbook.md#managed-identity-activation-and-recovery).

For rollback to a release that predates the key, switch identity authority back
through the approved recovery procedure first. Set `deploy_ory = false` and
apply with the current wrapper. Check that the Ory network and services are gone,
then remove the key and roll back. Older releases reject the unknown key even
when it is false. Teardown preserves all three databases.

If the installed wrapper predates Ory, manually remove only the containers labelled
for the Ory release. Then detach `db`, `nora`, `presence` and `analytics` from
the Ory network where attached, remove that network and apply the base release
to reconcile the consumers. Under the normal deployment lock, with project
`nora` and the default network name, the teardown commands are:

```sh
ory_containers=$(docker ps -aq --filter label=com.docker.compose.project=nora \
  --filter label=io.nora.release.ory=true)
if [ -n "$ory_containers" ]; then
  printf '%s\n' "$ory_containers" | xargs docker rm -f
fi
ory_network=$(docker network ls --filter label=com.docker.compose.project=nora \
  --filter label=com.docker.compose.network=ory --format '{{.Name}}')
if [ -n "$ory_network" ]; then
  for service in db nora presence analytics; do
    docker ps -aq --filter label=com.docker.compose.project=nora \
      --filter "label=com.docker.compose.service=$service" --filter "network=$ory_network" |
      while read -r container; do docker network disconnect "$ory_network" "$container"; done
  done
  docker network rm "$ory_network"
fi
```

Teardown leaves `keto-read` behind, empty and unused; remove it with `docker network rm` after
the base release has recreated `bridge-projection`.

NOR-143 owns installation of the updated wrapper, a read-only census of
existing non-superuser login roles before provisioning, and adding Ory services
to Komodo's `ignore_services` if service discovery ever includes them.

## The issuer

Ory Hydra is the [issuer](../design/api/callers.md#client-sign-in): it tells an
[app](../design/api/callers.md#apps) who somebody is, and holds client sign-ins. It is installed behind
the same `deploy_ory`, once Nora is pointed at it. An installation that does not name it runs none and
needs no new credential.

It stands on a network of its own, `ory-issuer`, with Nora and the database: whoever reaches its admin
port can answer for anybody, and so can whoever reaches Kratos's, so neither is on the other's network.
It keeps to the `hydra` role and database, and nobody but you registers a client at it.

1. **Update the installed wrapper first**, `komodo_deploy.py` with `secret_delivery.py`, as
   [Komodo's page](../../deploy/komodo/README.md) says. An older one leaves the issuer out without a word.
2. **Add its credentials** to `secret.toml`, each made on its own with `openssl rand -hex 32`:
   `ORY_HYDRA_DB_PASSWORD`, `ORY_HYDRA_SECRET_SYSTEM`, `ORY_HYDRA_SECRET_COOKIE` and
   `ORY_HYDRA_PAIRWISE_SALT`. The apply refuses a missing or short one before it pulls anything.
   **Keep the salt for good and in your backup**: every number an app was told is made with it, so with
   another one everybody is a stranger to every app.
3. **Name it** in `config.toml`. Its public side is on the portal's origin, over `https`, or at
   [an address of its own](#two-addresses):

   ```toml
   [identity.managed]
   deploy_ory = true
   hydra_admin_url = "http://hydra:4445"

   [api.public]
   enabled = true
   portal_origin = "https://nora.example"
   url = "https://nora.example"
   ```

   The host in `hydra_admin_url` must be exactly `hydra`, the service's name. With any other, Nora is taken
   to ask an issuer that runs elsewhere, and the apply installs none without a word.
4. **Apply with the wrapper.** It makes the role and the database, migrates, waits until the issuer is
   healthy, and then recreates Nora. While `[api.public]` is enabled it also joins the public door to the
   issuer and opens [the way to it](../../deploy/portal/README.md#the-way-to-the-issuer) at its
   address. A `nora public-door` you run yourself you join to `ory-issuer` yourself.
5. **Check it** from outside, at the issuer's address: your origin, or `issuer_url` where that is
   [another](#two-addresses). The first line it prints must be that same address, and nothing more:

   ```bash
   curl -s https://nora.example/.well-known/openid-configuration | jq -r .issuer
   ```

Back up the `hydra` database with the other three; to move it, set `ORY_HYDRA_DSN` as for theirs.

To remove the issuer, unset `hydra_admin_url`, `url` and the apps, and apply. Its containers, the way to it
and its network go, the release's own door is taken off that network, and its database stays. **First take
off whatever you joined to it yourself**, such as a public door of your own:

```bash
docker network disconnect nora_ory-issuer <its container>
```

Docker keeps a network that something still uses, and the apply would then fail with the issuer's
containers already gone.

### Two addresses

The web app and the issuer can each have a host. Say both, and leave `url` with the portal:

```toml
[api.public]
enabled = true
portal_origin = "https://portal.example"
url = "https://portal.example"
issuer_url = "https://auth.example"
```

| name | is | send it to |
|---|---|---|
| `portal.example` | the web app, its sign-in pages, Nora's API | `127.0.0.1:3401` |
| `auth.example` | the issuer alone: five addresses, and a 404 for all others | `127.0.0.1:3401` |

- **Both go to the same port**, and the tunnel passes on the host as the browser asked for it: the file
  server tells the two apart by nothing else. Kratos, Keto and Hydra's admin port get no name.
- **The wrapper writes the rest**: Hydra's own address, and the portal's pages that it sends people to.
  It refuses an `issuer_url` that is not `https`, has a path, or is on the host of either other address.
- **Update the installed wrapper before you set it.** One that knows one address alone sends people to
  sign-in pages on the issuer's host, where nobody can sign in.
- **The issuer's address is for good, as the salt is.** An app knows somebody by that address and their
  number together: change either and everybody is a stranger to every app, and each app has to be told.
  So choose between one address and two before the first app is named.
- **What was registered elsewhere stays with the portal**: passkeys and the platforms' callbacks.

### Letting an app know who somebody is

One command registers the app, and one entry names it. Nora consents only where the two agree and ask for
nothing more, so give exactly this. With the release's Compose project `nora`:

```bash
docker exec -i "$(docker ps -q --filter label=com.docker.compose.project=nora --filter label=com.docker.compose.service=hydra)" \
  hydra import oauth2-client --endpoint http://127.0.0.1:4445 <<'JSON'
[{"client_id": "example-game", "client_name": "Example Game",
  "redirect_uris": ["https://game.example/enter/back"],
  "grant_types": ["authorization_code"], "response_types": ["code"], "scope": "openid",
  "subject_type": "pairwise", "token_endpoint_auth_method": "none",
  "authorization_code_grant_access_token_lifespan": "12h"}]
JSON
```

The last line is how long the app lets somebody stay. Then add the same id and address under
[`[api.apps]`](configuration.md#apps) in `config.toml`, with the same time in seconds as `stay_seconds`, and
restart Nora and the public door. Without that line both are an hour. The portal shows its page Game
from then on.

Give whoever runs the app three things: the issuer, which is your origin or
[its own address](#two-addresses); the client id; and that it is a
public client with PKCE (`S256`) and the scope `openid`. The app reads `sub` and `name` from the ID token. It
exchanges the code from its own server, because the issuer answers no other site's page.

**Whether somebody is still in** the app asks itself, from its own server, for instance once a minute for each
person who is there: `GET /userinfo` at the issuer, with the access token of their sign-in as
`Authorization: Bearer`. The app keeps that token no longer than they stay, and lets nobody stay longer than it lives.

| answer | means |
|---|---|
| 200, with the same `sub` | they are still in |
| 401, and 401 again some seconds later | they are out: end their stay. They were suspended, left their last unit or unlinked an account, or the app was taken away here |
| anything else, or none | nothing about anybody: ask again later, and end nobody's stay for it |

**One 401 is not enough.** The issuer also refuses when a single question to its database fails, and nothing
tells that refusal from a true one. So ask again a few seconds later before you put somebody out.

Nora ends it at the issuer on her next pass, within `[identity.onboarding] retry_seconds`, a minute unless you
set it, and tries until it is done. It ends once more half an hour later, for a sign-in that was under way,
so whoever came back meanwhile signs in to the app once more.

| to | do |
|---|---|
| change the redirect address | `hydra delete oauth2-client <id>` in the same container, create it again, change the entry; on another host everybody is a stranger to the app |
| change how long people stay | the same, with the time in both; everybody in the app signs in again, as the same people |
| go back to a release from before `stay_seconds` | first take the line out of the entry and register the client again without its last line; that release refuses to start with the one, and refuses everybody with the other |
| take the app away | delete the client and the entry; an app that asks is refused from then on, for everybody |
| see why somebody is refused | they need a current membership of some unit, or of a room in one; if everybody is refused, `hydra get oauth2-client <id> --format json-pretty` in the same container, against the options above |

### An app inside Discord

Discord can show an app as an Activity. No page of the portal opens in the frame it stands in, so there
[the app's server asks Nora](../design/web/sign-in.md#inside-discord) in place of the browser. The app is
registered and named as above; this comes on top:

1. **In Discord's developer portal**, turn on proxy authentication in the application's Activities settings; Discord
   calls it beta. It then signs who sent each request that it passes to the app.
2. **In `config.toml`**, add that application's id and public key, both on its General Information page, as
   [`[api.apps.<id>.discord]`](configuration.md#apps), and restart Nora and the public door.

The app's server then sends this to `POST /v1/sign-in/app` at the portal's address (`url`), never to the issuer's
own, as one JSON object. All fields are text, all are needed, and one that is not here is answered 400:

| field | is |
|---|---|
| `client_id`, `redirect_uri` | exactly those of the entry |
| `scope`, `code_challenge_method` | `openid` and `S256` |
| `nonce` | as in any sign-in, 8 to 256 characters |
| `code_challenge` | of a verifier that the app's server keeps |
| `payload`, `signature`, `timestamp` | the headers `X-Discord-Proxy-Payload`, `X-Signature-Ed25519` and `X-Signature-Timestamp` of the person's request, as they came |

| answer | means |
|---|---|
| 200, `{"code": "…"}` | exchange it at the issuer with the verifier and the same `redirect_uri`, as after a sign-in in a browser. The number and the name are the same |
| 403, `{"error": "refused"}` | this person does not come in, or the request, the note or the settings do not fit; it never says which |
| 503, `{"error": "unavailable"}` | it could not be told: try again. The door's log says why |
| 400 | a field is missing, not of its form, or not one of these |
| 403, `{"error": "forbidden"}` | the request names an `Origin`, as a page's does: call it from the server |

- **A note is good for as long as `stay_seconds`**, counted from when Discord made it, and never past the 12 hours
  Discord gives it. One that is too old is refused, and only a newer one from Discord helps. Discord's proxy sends the
  same one again while the app stays open, so where people play for longer than an hour or the app signs them in
  again, give the entry `stay_seconds = 43200`. The app can ask Discord for a new one with its SDK's `requestProxyTicketRefresh`.
- **What the door logs.** For every 503, one line with the app's id and what failed; and for a 403 one line with the
  app's id only where the client at the issuer is not what the entry says. Every other 403, and each 400, is
  not logged: it is about the person, their note or the app's request, about an app or a `discord` entry that
  is not there, or the issuer no longer knew the question it had just asked. No line names a person, an account, a note or a code.

  | in the line of a 503 | look at |
  |---|---|
  | `transport:…`, `status:…` | whether the door's machine can open the issuer's address, and Hydra's admin port |
  | `issuer-slow` | the whole way took over 10 seconds |
  | `issuer-led-astray:…` | the client at the issuer: it is not registered, or not with this redirect address or scope; or the portal's pages that Hydra is told |
  | `redirect:…`, `malformed-body`, `no-location` | what answers at the issuer's address: something else than Hydra does |
  | `holder-unread` and any other | Kratos, Keto, or Nora's database |
- **The door reaches the issuer at its public address**, as the app's server does. So the door's machine must
  be able to open the issuer's address; if it cannot, nobody comes in and the answer is 503.
- **Before going back to a release that does not know this**, take the `discord` table out of the entry: that release
  refuses to start with it.

## On AWS

The [AWS stack](../../deploy/aws/README.md) runs the same Kratos and Keto, with the settings of
`deploy/ory/`, on the installer's own PostgreSQL, behind an API Gateway that lets in only calls
signed by an AWS role with the right to make them. Its output `SignInToml` holds the settings:

```toml
[identity.managed]
region = "ap-southeast-1"
kratos_admin_url = "https://ID.execute-api.ap-southeast-1.amazonaws.com/kratos-admin"
kratos_public_url = "https://ID.execute-api.ap-southeast-1.amazonaws.com/kratos-public"
keto_read_url = "https://ID.execute-api.ap-southeast-1.amazonaws.com/keto-read"
keto_write_url = "https://ID.execute-api.ap-southeast-1.amazonaws.com/keto-write"
```

With `region`, every call Nora, her public door, `presence` and `analytics` make to Kratos, Keto
and Hydra carries the AWS signature of the role the process runs as, over its method, path, query,
body and the headers Nora sets. She finds that role as she does
[for files in S3](configuration.md#files-in-amazon-s3), and renews its keys before they end.

- **What is refused.** `region` beside `kratos_admin_key_env` or `keto_key_env`, and an address
  that is not HTTPS or not an API Gateway of that region. A process that finds no role does not
  start, and says that `region` cannot be used.
- **When the role's keys cannot be renewed later,** or the gateway itself refuses a call, the
  answer is unavailable, never that a person is signed out or unknown.
- **The clock matters.** AWS refuses a signature whose time is more than a few minutes off.
- **Passkeys belong to the stack's own address,** at which its web app opens. The stack tells Kratos.
- **What is missing.** The stack runs no Hydra, so there are no client sign-ins, and no
  [app](../design/api/callers.md#apps) learns who somebody is.
- **The first admin.** The two commands that
  [hand people over and make the first admin](../engineering/managed-identity-handoff.md) sign the
  same way when they are given `--region`, with a role that has `SignInAdminPolicy`.
  Run them from a checkout on a machine that has the role, reaches Nora's database and holds her
  identity and policy files. The stack makes no such place, and Nora's image does not hold the
  commands.

## Kratos

Kratos owns the managed identity record, authentication credentials and identity
lifecycle. Its Admin API can create an identity without login credentials. Nora
uses a schema appropriate to platform-originated identities, without inventing email
addresses or treating every platform account as an OIDC login credential.

The v26.2.0 surface Nora uses is the Admin identity lifecycle plus session
inspection: `POST /admin/identities` to create (schema id, traits, `external_id`,
state, metadata — credentials optional and normally absent for
platform-originated identities), `GET /admin/identities/{id}` and
`GET /admin/identities/by/external/{externalID}` to read back,
`PATCH /admin/identities/{id}` (JSON Patch) to update traits or state,
`GET`/`DELETE /admin/identities/{id}/sessions` to inspect and invalidate an
identity's sessions, `DELETE /admin/sessions/{id}` for one session, and
`GET /sessions/whoami` to validate a presented session (200 with the session and
its identity; 401/403 when it is not valid). `GET /schemas/{id}` exposes the
configured identity schema.

People's own [passkeys and second factor](../design/web/sign-in.md#passkeys-and-the-second-factor)
use Kratos's API flows on the public listener, called by Nora and never by a browser:
`GET /self-service/login/api` and `POST /self-service/login` to sign in with a passkey or,
with `aal=aal2`, to prove a second factor; `GET /self-service/settings/api` and
`POST /self-service/settings` to add or remove one. What somebody has set up is read with
`include_credential=passkey`, and a second factor is removed with
`DELETE /admin/identities/{id}/credentials/totp`. Kratos answers 500 when a new passkey
does not check out, so Nora reads its reason to tell that from a fault. A person's own word
for a proof and the account it was added through are kept in the identity's
`metadata_admin.proofs`, by Nora's id for the proof.

Signing in with a code, and every change of a proof, need Kratos's recovery turned on with
codes: Nora opens the session through Kratos's admin recovery code. A Kratos that has
`selfservice.flows.recovery.enabled` or `selfservice.methods.code.enabled` off
opens none, and Nora answers that sign-in is unavailable.

The released Kratos has the sign-in settings of `deploy/ory/kratos/kratos.dev.yaml`, which her
sign-in is tested against, all but the passkey. That one names the portal, so the installed wrapper
adds it from `[api.public] portal_origin` while that door is enabled; without it `ways` says that no
passkey is offered. A Kratos of your own needs them all. What they are for:

| setting | value | because |
|---|---|---|
| `selfservice.methods.passkey` | enabled; `rp.id` the portal's host, `rp.origins` its exact origin | a passkey belongs to one site; for another one Nora offers none |
| `selfservice.methods.totp` | enabled, `issuer` as the app should name it | the second factor |
| `selfservice.methods.code.passwordless_enabled` | `true` | Kratos otherwise refuses to remove a last passkey; no identity has an address, so it signs nobody in |
| `session.whoami.required_aal`, `selfservice.flows.settings.required_aal` | `aal1` | otherwise whoever sets up a second factor can no longer sign in with a code |
| `session.lifespan` | `720h` | how long somebody stays signed in; Kratos's own is a day |
| `selfservice.methods.password`, `link`, `selfservice.flows.registration`, `verification` | off | nobody signs in with a password or a mail, and a stranger gets no identity |

`rp.id` is final: passkeys made for one host stop working when it changes.

`external_id` is identity correlation, not ownership evidence: it is unique across
identities, and a duplicate create answers 409 — Nora reads back the existing
identity by `external_id` and never assumes a colliding registration intended
the same identity. Nora's own canonical key survives; the Kratos
identity id is stored as a binding, not substituted into historical references.

The initial file admission goes further: each identity it creates carries
`metadata_admin` naming the import and its intended effect, stamped on the
create call itself. That admin-only marker is the durable command evidence an
interrupted import recovers through — a collision whose record lacks it is
foreign and refused untouched, and neither `external_id` equality nor
holder-editable traits substitute for it. It marks which command created the
identity; it never decides account ownership.

The managed identity schema carries descriptive traits only — a display name and the
non-matchable labels — because a
platform-originated identity may have no email, password or OIDC credential at
all. The declared schema source lives at
`deploy/ory/kratos/identity.schema.json`: credentialless, closed to additional
properties and carrying no account ownership in mutable traits. No fake email
is manufactured to satisfy a schema; batch upsert is
not part of this integration. The only credential Nora attaches is a platform account that
[signs its person in](#signing-in-with-discord).

Nora makes an identity without a name. She writes `display_name` when somebody begins a passkey or an authenticator
app, because Kratos puts it beside the new one on their device, and never reads it as their name. Somebody without a
name in her record has their id there: Kratos offers no passkey without a label.

The [social opt-out](../design/identity/identity.md#social-consent) is no trait: Nora holds it in the table
`person_consent`, one row for each id, and never reads or writes it here. The schema still allows a `social` trait,
because identities made by an earlier release carry one.

When Nora starts she looks for ids that have no answer in her record. For each she reads the identity here once and takes
its `social` trait, its name if she has none for the person, and an `inactive` state as a suspension; she changes nothing
here. While Kratos is away she does not start and tries again, and until an id has an answer every other process treats
its choice as unknown. An id without a readable answer here stays unknown until its holder chooses. The log line
`person facts` says how many were taken and how many stay without one.

An earlier release that runs again reads and writes the trait, so it does not know a choice made since the update. A
choice made while it runs is brought into Nora's record at the next start of a later one.

Identity `state` is `active` or `inactive`. The v26.2.0 specification text
claims the value "has currently no effect", but the v26.2.0 source enforces it:
`Identity.IsActive` checks state, `Session.IsActive` requires the identity to
be active, `ManagerHTTP.FetchFromRequest` refuses an inactive session, and
`ActivateSession` refuses to mint a session for an inactive identity. Nora
makes every identity active and never sets one inactive: she holds a suspension in
`managed_person.lifecycle`, and refuses the person at each of her own doors while
Kratos may still sign them in and call their session valid. Only an earlier release made
identities inactive. Letting such a person in again ends their sessions here, sets
`state=active` and then writes her own record. While Kratos is away nothing changes,
and the same request is made again later.

Nora's service controls the identity binding and verified account associations.
They are not user-editable profile traits. Kratos metadata is not a replacement
for uniqueness constraints or authorization at Nora's binding store. Public
identity views do not enumerate private account identifiers or memberships.

Keto answers scoped permission questions over canonical identities and resources.
It does not discover accounts, prove ownership or decide that two identities are the
same. Identity state, ownership and permission decisions remain distinct inputs
to admission.

The managed backend is pinned to self-hosted Ory Kratos v26.2.0 and Ory Keto
v26.2.0 — OSS builds, with no OEL or Ory Network capabilities assumed. The
versioned API specifications are the contract reference:
[Kratos](https://raw.githubusercontent.com/ory/kratos/v26.2.0/spec/api.json),
[Keto](https://raw.githubusercontent.com/ory/keto/v26.2.0/spec/api.json).
Compose pins each image by digest. Development instances run the OSS servers' own
development modes — Kratos `serve --dev` with a sqlite DSN and a mounted
identity schema; Keto `serve` with a sqlite DSN and the OPL namespace file at
`namespaces.location` — each reachable only from Nora's service, with the Admin
API kept off any public listener. The pinned development configs live at
`deploy/ory/kratos/kratos.dev.yaml` and `deploy/ory/keto/keto.dev.yaml`;
`kratos migrate sql` and `keto migrate up` are the one-time prerequisites
before the first `serve`.


### The first person

While nobody looks after Nora, whoever runs her prints the link with which the first person comes in
([design](../design/system/connections.md#set-up-from-nothing)). In the container of Nora or of the public door:

```bash
nora setup
```

It prints `<portal_origin>/set-up#<secret>` on standard output and nothing else there. The first person opens
it, says what they are called and makes a passkey; from then on they hold every management action on the
instance. It works once, for an hour, and printing another ends the one before.

- **The address comes first.** `[api.public] portal_origin` must be `https`, or `localhost` on this machine, and the
  same as Kratos's passkey origin. The command says when nothing of Nora's answers there yet, and prints the link anyway.
- **It is refused once somebody looks after her**, or ever did: who may *delegate* on the instance or on anything in it, by
  Nora's own record. Then [name an administrator](../engineering/managed-identity-handoff.md#bootstrap-the-first-admin).
- **The link is a secret.** Whoever uses it first looks after her. Only its digest is kept, so a lost one is
  replaced by running the command again. Ten beginnings with one link are the most.
- **An attempt that was left** keeps an identity in Kratos that Nora does not know, so it can sign in nowhere.

### Passkeys at the host

What a person cannot safely do alone in the web app is done with them by whoever runs Nora
([design](../design/web/host-proofs.md)). In the container of the public door or of Nora:

```bash
nora passkeys show "Ada"                          # what they have, with the id of each
nora passkeys remove "Ada" passkey:0a1b2c --by me # remove one; signs them out everywhere
nora passkeys code "Ada" --by me                  # a code for a manager who has none left
```

A person is named by id or by their exact name, and `--by` is who you are: the journal keeps it.
An [AWS stack](../../deploy/aws/README.md#deploy) has no such container: its step 3 runs the commands
on your own machine.

- **An administrator named at the host**, who manages something and has no passkey yet: `code`. The first one
  of a new installation [comes with a link](#the-first-person) instead.
- **Somebody who lost theirs:** `remove` each lost one, then `code`.
- **After a borrowed phone:** ask the person which are theirs, and `remove` every other one. They add
  another with one of their own, or as somebody who lost theirs.

A command that says it could not be finished may have done a part: run the same one again until it says
they are signed out everywhere, for until then somebody may still be signed in. Somebody suspended is let in again first.

Say the code to the person face to face or in a call, never in a chat. They sign in as always, choose
to add a passkey under You, and type it when Nora asks. It works once, for that person alone, for ten
minutes; a new one ends the one before. Somebody who manages nothing needs none: a sign-in code is
enough for their next passkey.

### Signing in with Discord

An installation offers it once both sides are set; the design is
[at a platform's own sign-in](../design/web/sign-in.md#at-a-platforms-own-sign-in).

1. In Discord's developer portal, take the application whose client is `DISCORD_CLIENT_ID`, or
   make one, and add the redirect `https://<portal>/self-service/methods/oidc/callback`. The
   path is Kratos's own; a page of the web app answers there, and it comes with the web app.
   Until that page is served nobody can finish a sign-in.
2. Put that client's `DISCORD_CLIENT_ID` and `DISCORD_CLIENT_SECRET` in `secret.toml`.
3. Copy `deploy/ory/sign-in-discord.compose.yaml` to `compose.d/` under the runtime root and
   write the portal's exact origin in it. It holds no secret.
4. Apply the installation with the wrapper, `deploy_ory` on. Without either credential the
   apply stops before it changes anything.
5. Set `[identity.managed] sign_in_providers = ["discord"]` and restart the public door.

The file gives the installed Kratos these settings through its environment, because the
release's own definition of the service is applied last and starts Kratos with its one file.
It also joins Kratos to `kratos-out`, a network of its own that has a way out: Kratos asks
Discord itself, and the `ory` network has none. The released `docker-compose.yml` carries
none of this.

| Kratos setting | why |
|---|---|
| `selfservice.flows.registration.enabled: false` | Kratos's default is `true`, and a stranger would get an identity. Keep it closed wherever Kratos can be reached. |
| `selfservice.methods.oidc.config.base_redirect_uri` | must be `[api.public] portal_origin`; otherwise Nora offers no sign-in |
| the provider's `id: discord` | Nora names each account `discord:<user id>` in Kratos |
| the provider's `pkce: force` | Kratos uses no proof key at Discord by itself; without one Nora offers no sign-in. It also makes the return address one for all providers. |
| `sqa.opt_out: true` | with a way out, Kratos would send Ory data about its use |
| `log.level: warning` | at `info` Kratos writes the address the browser is sent to, its `state` included |

When Kratos has no such provider, or a setting above is not as it must be, the step answers
`unavailable` and the door warns once. A session Kratos opened for a stranger is refused and
ended, with an error in the log.

The door calls, on the public listener, `GET /self-service/login/api` with
`return_session_token_exchange_code`, `POST /self-service/login`,
`GET /self-service/methods/oidc/callback`, `GET /sessions/token-exchange` and, to tell an
unknown account from a fault, `GET /self-service/login/flows`. Kratos reports several refusals only in
words, which are matched for v26.2.0; check them when the pin moves. A door that restarts ends the
sign-ins under way, which begin again.

It keeps the `oidc` credential of every identity equal to the binding store's accounts, with a
JSON Patch of `/credentials/oidc`, under the store's lock because Kratos writes an identity
whole. An account that ended is taken away before it is given to somebody else. An identity
without an `external_id` that holds an account Nora has since admitted is somebody who
registered at Kratos: it is deleted when the account is handed over, with everything on it
(other ways in, traits and sessions), and the door warns. One with an `external_id` never is.

To switch it off, empty `sign_in_providers`, take the file from `compose.d/` and apply again;
do it before `deploy_ory` is switched off. The credentials stay in Kratos and sign nobody in
without a provider.

### Signing in with Telegram

Kratos has no part in it: the public door is Telegram's client itself
([design](../design/web/sign-in.md#telegram)). It takes a bot, which may be the one Nora writes with;
people see that bot's name and picture when they are asked.

1. In Telegram, open the **@BotFather** app, choose the bot, then **Login Widget**.
2. A bot that signed people in the older way is first switched to **OpenID Connect** there.
3. Under **Allowed URLs** add `https://<portal>/self-service/methods/oidc/callback`, with the exact
   `[api.public] portal_origin` in the place of `https://<portal>`. Telegram sends nobody anywhere else:
   until it is there, its page says `redirect_uri required`.
4. Leave **Advanced** on `RS256`; Nora takes no other signature.
5. Put the **Client ID** and **Client Secret** it shows in `secret.toml` as `AUTH_TELEGRAM_ID` and
   `AUTH_TELEGRAM_SECRET`.
6. Add `"telegram"` to `[identity.managed] sign_in_providers` and restart the public door.

The door asks `https://oauth.telegram.org` for `/token` and `/.well-known/jwks.json`, and nothing else
of Telegram's. A client that Telegram does not know and a Telegram that does not answer are logged
without any of what they said. A token that does not fit is logged with the name of the claim, such as
`id missing` or `nonce wrong`, never with a value. A new secret ends the sign-ins under way, which
begin again.

The two credentials also switch on the older portal's own Telegram sign-in (`app`, where
`[identity] backend` is `managed`), as Discord's are one pair for both:

| to switch | do |
|---|---|
| this one off | take `"telegram"` out of `sign_in_providers`; the older portal's stays |
| both off | take the two credentials out of `secret.toml` |
| this one on alone | put them under other names, and name those in `[identity.managed] telegram_client_id_env` and `telegram_client_secret_env` |

The older portal comes back to `/api/auth/callback/telegram` on its own address. Until that is under
**Allowed URLs** too, its button leads nowhere.

## Keto

Nora publishes to Keto through `PATCH /admin/relation-tuples` (204 on commit;
400/404 on invalid deltas) and reads on the read API through
`GET /relation-tuples` (paginated listing with `page_size`/`page_token`) and
`POST /relation-tuples/batch/check`. `PATCH /admin/relation-tuples` applies an
array of `insert` and `delete` deltas inside one database transaction: a failing
delta rolls back every change in the batch, and Nora follows each patch with a
full `GET /relation-tuples` read-back so completion is claimed only when the
store matches the desired tuple set. Because Keto stores a repeated tuple twice,
Nora diffs the current tuples before patching and never inserts a tuple that is
already present.

`POST /relation-tuples/batch/check` checks multiple tuples in one HTTP 200 call,
returning a `results` array aligned with the input `tuples` order (`allowed`
boolean plus optional `error` string per item). Keto v26.2.0 defaults
`limit.max_batch_check_size` to `10` (schema range `1..65535`); both
`deploy/ory/keto/keto.dev.yaml` and the installed release `ory-keto` config in
`docker-compose.yml` raise `limit.max_batch_check_size` to `256` while keeping
`limit.batch_check_max_parallelization` at its default of `5`, so multi-question
batch checks (where each resolved `speak` or `view` question evaluates the
identity's permit, *anyone*'s permit and the identity's `blocked_` permit)
complete in minimal round-trips without unbounded concurrent reads. Redirects
are refused rather than followed, and any HTTP failure, length mismatch,
malformed body or per-item `error` marks every question it touches
`unavailable`, never allowed or denied. `POST /opl/syntax/check` validates an
OPL document's syntax during contract checks.

The declared OPL namespaces (`deploy/ory/keto/namespaces.ts`) hold only
containment (`instance`, `unit`, `space`) and the per-action grant/deny
relations (`grant_*`, `deny_*`) — there are no role relations (`member`,
`admin`, `restricted`). Every statement lives in Nora's `access_statement` table
with its source; publishing rebuilds Keto to match the statements in force over
the current resource registry.

Keto refuses with 404 to delete an entry that names a namespace its model does not declare, and one
such entry stops every publish. So a namespace that is no longer written stays declared, empty, until
no install can hold an entry of it.

Keto does not validate that a tuple's object exists or that a claimed room
really sits inside the named unit — a check over objects with no matching
relationships answers deny, not error. Existence and containment are therefore
Nora's own validations — at write time for the tuples it publishes and at
request time for the scope a caller names — and a malformed, conflicting or
unparsable check response is `unavailable`, never allow.

The development service runs `keto serve` with a sqlite DSN and
`namespaces.location` pointing at the OPL file — the config key whose URI
holds the namespace source in the v26.2.0 schema, with
`experimental_strict_mode: true`. Computed permits are authoritative: even a
direct tuple named `manage_members` cannot bypass its restriction rewrite.
Management writes the separate grant/deny relations, never computed permits.
The pinned engine implements this mode; it is a required part of the model,
not an optional availability choice. `limit.max_read_depth: 16` accommodates
three-scope inheritance and the per-permit denial rewrites; the default depth
of five cannot evaluate the complete declared hierarchy. The pinned development config is
`deploy/ory/keto/keto.dev.yaml`; `keto migrate up` is the one-time
prerequisite. The write and read APIs stay on private listeners. The installed
network membership above controls which services can reach the write listener.

### The record and the grants compared

Nora can answer every access question [from her own record](../design/identity/access.md#one-record-one-answer) as well.
Whether that says the same as Keto on an installation is asked on the installation itself:

```bash
docker exec nora uv run --no-sync python -m nora access compare
```

It asks both about every person, nobody and somebody unknown, on every resource, for every action, and prints how many
answers were alike and how many were not, by action and kind of resource: numbers alone, never a name, an id or a
room. Of an id that was retired by a link it asks whether Keto still holds something. It only reads. Twelve people and sixty rooms take a few seconds. What differs is asked again up to twice, three
seconds apart, so a change that is being published meanwhile is not counted.

| it ends with | exit | what to do |
|---|---|---|
| `no difference` | 0 | nothing |
| `… differences` | 1 | `only record`: the record allows and Keto does not. `only grants`: Keto allows what the record does not. A line above it says how many narrowed people wait to be published; run it again once none does |
| `what was answered is alike, but not everything was` | 2 | see the lines above it: a service gave no answer, or Nora has not listed a server's rooms within the last minute |
| `nothing compared: …` | 2 | the reason stands there, or the kind of fault alone |

## Sources

- [Ory identity model](https://www.ory.com/docs/kratos/manage-identities/overview)
- [Administrative identity creation](https://www.ory.com/docs/kratos/manage-identities/create-users-identities)
- [Keto permission model](https://www.ory.com/docs/keto/modeling/create-permission-model)


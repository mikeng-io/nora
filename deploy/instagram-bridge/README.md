# The Instagram bridge

For whoever runs or changes Nora's connection to Instagram. A Go program that holds her Instagram
session, hands what arrives to Nora and sends what she says. What crosses it and why is in
[its design](../../docs/design/platform/instagram.md).

It is written in Go because the only usable client for Instagram is:
[mautrix-meta](https://github.com/mautrix/meta)'s `instameow`, used here as a library, without a
Matrix server. It stands on the private network and publishes no port, because it holds the whole
account.

## Its session

The session is a browser's cookies, not a pairing. A password sign-in from a server is the riskiest
first contact an account can make, and the library cannot answer a captcha. So a person signs in
with a browser on a home connection and hands the bridge that session.

A challenge by Instagram is a normal state. The bridge goes on running and its health says so; a
restart ends no challenge.

## Who may ask it

| address | who | with |
|---|---|---|
| `/live`, `/ready`, `/metrics` | anybody on the private network | nothing |
| `/v1/…`: [Nora's `platform` contract](../../docs/design/api/contracts.md) and its health | Nora, the publisher of the room lists, the operator | a credential of their own; the bridge holds only what recognises it |
| `/health`, `/accounts…`, `/posts…`, `/mentions` | the social reader, the session probe | `NORA_BRIDGE_TOKEN` |
| `/social/actions`, `/social/state` | the social write bridge | `NORA_INSTAGRAM_WRITE_TOKEN` |

The last two rows keep their own shape until the `sources` contract serves what they say.

`nora auth service` prints a credential and what recognises it. Without `NORA_BRIDGE_RECOGNISER` the
bridge goes on capturing, `/ready` answers 503 and names the setting, and Nora cannot ask.
Every other setting is in [the compose file](../../docker-compose.yml).

## Changing it

```bash
cd deploy/instagram-bridge
go vet ./... && go test ./...
```

The tests need no account: `internal/gateway/instameow/fakeig` stands in for Instagram. Those of the
record of operations run over a throwaway PostgreSQL named by `NORA_TEST_PG_DSN`, and are skipped
without it.

`make api-contract` writes the contract document the image is built with. To hold the running
program to [the suite every server of Nora's API is held to](../../tests/README.md):

```bash
uv run pytest tests/integration/test_instagram_bridge_conforms.py
```

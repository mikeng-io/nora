---
class: operations
subject: how a person signs the nora command in to a Nora, and connects outside models to her over MCP
owns:
  - "connecting a client: installing nora-cli, signing it in to a Nora, and configuring an MCP client to run `nora mcp`"
links:
  - {to: docs/design/api/clients.md, rel: derives}
  - {to: docs/design/api/callers.md, rel: derives}
  - {to: docs/operations/install.md, rel: uses}
---

# The command line and MCP

The `nora` command calls a Nora from any computer: for you in a terminal, and for an outside model as an
[MCP](https://modelcontextprotocol.io) server. It needs none of Nora's server there, no Docker and no database. What
each may do is decided by Nora on every request ([design](../design/api/clients.md)).

The two sign in apart, on purpose. **Your own sign-in reads everything you can**, private rooms included, so keep it for
your terminal and your scripts. **An outside model gets an MCP grant**, which reads less and changes nothing unless you say so.

## Install it

```bash
brew install mikeng-io/tap/nora     # or: pipx install nora-cli, or: uv tool install nora-cli
nora --version
```

It runs on macOS and Linux with Python 3.11 or later. From a checkout of this repository,
`uv tool install ./packages/nora-cli` installs it.

The Nora you call needs her [web app](install.md#where-the-web-app-is), since you approve each sign-in there.

## Your own sign-in

```bash
nora login https://nora.example     # shows an address and a code: open it, type the code, approve
nora get health                     # read a collection
nora get documents --filter limit=5 --json
nora do files.archive --field subject=<id> --field observed_revision=3   # change something, and wait for how it ended
nora logout https://nora.example    # ends the sign-in at Nora too
```

- **What there is to read and do** is in the web app at `/api`, and in `/v1/contract`. What needs a fresh proof of who you
  are is done in the web app alone.
- **`nora do` prints the operation's id first.** If the answer is lost, the same command with `--id <id>` asks how it ended
  and does nothing twice.
- **The exit code says how it ended**: 0 done or found, 1 nothing found, 2 wrong use, 3 unavailable or not known, 4 not
  signed in, 5 refused.
- **A credential is never an argument.** Give it with `--secret-stdin <field>`.
- **Several Noras** are kept side by side. Name one with `nora login … --instance home` and use it with
  `nora get … --instance home`.

### On the computer she runs on

Sign in as above, at `http://localhost:3401` where that is her address. Her private door, where whoever runs her calls as the
operator, is not published to this computer, so call it inside her container, from the instance's folder:

```bash
docker compose exec nora uv run --no-sync python -m nora get health
```

This needs no web app and no sign-in, but `NORA_OPERATOR_TOKEN` in `.env`. `nora init` makes one; by hand, take
`openssl rand -hex 32` and recreate `nora`. Each call says which door it takes.

## Connect an outside model

**1. Give the grant**, on the computer where the MCP client runs:

```bash
nora mcp login https://nora.example
```

It opens your browser, where Nora shows what is asked for and wants a fresh proof. The grant reads only. To allow a
change, name its kind, as often as you like: `--kind files.archive`. `--name "my editor"` is what you will see it
as in Nora.

**2. Have the client run `nora mcp`.** It speaks MCP on standard input and output, so the client starts it by itself.

Claude Code:

```bash
claude mcp add nora -- nora mcp --url https://nora.example
```

Claude Desktop (`claude_desktop_config.json`), Cursor (`~/.cursor/mcp.json`) and others that take the same form:

```json
{
  "mcpServers": {
    "nora": {
      "command": "nora",
      "args": ["mcp", "--url", "https://nora.example"]
    }
  }
}
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.nora]
command = "nora"
args = ["mcp", "--url", "https://nora.example"]
```

An app that was not started from a terminal may not find `nora`. Then write the whole path that `command -v nora` prints.

**3. That is all.** The token is renewed when it runs out, and several clients on one computer can share the grant.
Nothing secret stands in the client's configuration.

### What the model gets

- **Its tools are what Nora opens to the grant**: one for each thing it may read and each kind it may do.
- **What it reads leaves Nora**, for a model that somebody else runs. So she gives it nothing from private chats, no
  places or positions, and no settings or people's rights, [whatever you could see
  yourself](../design/api/clients.md#mcp).
- **What it does is in the audit log** as yours, with the grant it came through.

### Only the part it needs

A model chooses better among few tools, so start the server for what it is there for:

```bash
nora mcp --url https://nora.example --contract graph --unit <unit>
```

- **`--contract`** offers the tools of that contract alone; repeat it for more. A name the grant opens nothing of is refused.
- **`--unit`** asks every tool that takes a unit about that one, and the model is not asked for it. The list of rooms goes
  away, unless a tool still needs a room; then it tells that unit's.
- **`--unit` reaches only the tools that take a unit.** Documents, drafts, what the computer made, and anything read by
  its id still come from every unit the grant can read.
- **It is a focus and no lock.** The grant still reaches all it was given. To allow less, give a smaller grant.

### One read for a hook

What a hook prints into an outside model, such as a coding agent's at the start of a session, leaves Nora like any other
answer. So let it read with the grant:

```bash
nora get --mcp --url https://nora.example threads --unit <unit> --json
```

It uses the grant of `nora mcp login`, or the token in `NORA_MCP_TOKEN` or the variable that `--token-env` names. Your own
sign-in and the operator credential are never used in its place: without a grant it reads nothing and exits with 4.

### Where no browser can open

`nora mcp login --no-browser` only writes the address, but the answer has to come back to the same computer. Elsewhere, put a
grant's token in the variable `NORA_MCP_TOKEN`, or name another with `--token-env`. Nobody renews that one.

### End it

`nora mcp logout https://nora.example` ends the grant at Nora and forgets it here. You can also end it in the
web app, under You.

## When it does not work

| it says | do |
|---|---|
| `not signed in` | `nora login` for `get` and `do`, `nora mcp login` for `nora mcp` and `nora get --mcp`; neither counts for the other |
| `the grant opens nothing of contract …` | name one of those it lists after `--contract`, or give a grant that opens it |
| a sign-in was ended or refused | log out and in again with the same command |
| `cannot find how to sign in` | see that the address is the web app's own, over https or on this computer |
| the client shows no tools | run the same `nora mcp --url …` in a terminal: it says at once whether it has a sign-in, and Ctrl-C ends it |

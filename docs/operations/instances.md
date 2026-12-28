---
class: operations
subject: how another agent is added beside the first on one host, looked after, stopped and deleted
owns:
  - "added agent: an instance made by `nora instance add`, whose folder is `instances/<name>/` of the runtime root and is its only register"
  - "opening: the one time that the first agent is closed off from others and the shared servers are made ready for them"
links:
  - {to: docs/design/system/README.md, rel: uses}
  - {to: docs/operations/configuration.md, rel: uses}
  - {to: docs/operations/backup-and-upgrade.md, rel: uses}
  - {to: docs/operations/ory.md, rel: uses}
---

# More than one agent on a host

A host with one agent has nothing to do here: nothing of it changes until somebody adds a second. What an
[instance](../design/system/README.md#instances) is, and what several share, the design says.

| command | does |
|---|---|
| `nora instance add tim --address https://tim.example` | adds one and prints its [set-up link](../design/system/connections.md#set-up-from-nothing); run again after a stop half way, it goes on |
| `nora instance list` | every agent with its address, by what runs |
| `nora instance up [tim]` | brings one, or every one, to the release that is installed |
| `nora instance stop tim` | stops one; it keeps all it holds |
| `nora instance delete tim` | lists what a stopped one holds, asks for its name and deletes it; in a script, `--confirm tim` |
| `nora instance alone` | puts the first agent back as it was, once no other is left |
| `nora --instance tim setup` | any other command of Nora, in that agent's container; without `--instance`, in the first one's |

## The program

`nora` at the host is Python's standard library and the `docker` command, and does nothing that whoever may use Docker
there could not do by hand. It needs Python 3.11.

- **In a checkout** it is `scripts/nora_host.py`:

  ```bash
  ln -s ~/workspace/nora/scripts/nora_host.py ~/.local/bin/nora
  ```

- **On a release host** it stands beside the [release wrapper](../../deploy/komodo/README.md), and every release carries both.
  That folder is root's, so every command here is with `sudo`. Take the files out of the running image, look at what
  changes, and put them in place under the deploy lock:

  ```bash
  mkdir -p /tmp/nora-host && docker cp nora:/app/host/. /tmp/nora-host
  sudo diff -r /tmp/nora-host /etc/komodo/nora-deploy
  sudo flock /tmp/nora-deploy.lock cp -R /tmp/nora-host/. /etc/komodo/nora-deploy/
  sudo ln -s /etc/komodo/nora-deploy/nora_host.py /usr/local/bin/nora
  mkdir -m 700 ~/workspace/nora/instances
  ```

  Then do two things more, or `add` refuses or the next release leaves the added agents behind:

  1. Periphery sees the runtime root read-only. Give it `instances/` to write, as its
     [example](../../deploy/komodo/periphery.override.example.yml) says.
  2. Run `DeployStack` once by hand. The new wrapper then writes `installed.json` beside itself, by which the program
     knows the installation. Nothing is made anew by it.

  From then on it is `sudo nora instance …`.

`--root`, `--project` and `--compose` name an installation that stands elsewhere.

## Before you add one

- **An address of its own**, on a host name of its own. Passkeys belong to it, so it cannot be changed later. Let your
  proxy or tunnel lead it to the port that the command prints. On one machine alone, `http://localhost:<port>` does.
- **Room.** An agent takes about 1.1 GB of memory and each bridge up to 0.4 GB. With less than that or
  less than 3 GB of disk the command refuses, and `--anyway` goes on.
- **A name** of small letters, digits and hyphens. One that meets a container, network or volume of the host is refused.
- **`[media.rustfs]` at the first agent**, if its files are to be kept from the others by the store.

`--with discord,signal` gives it bridges, now or by the same command later. `--called` is what people call it.

## The first time

Today every process of the first agent is PostgreSQL's superuser and the object store's root, which could read any other
agent. So the first `add` changes that agent once. It says so and asks before it begins:

1. It makes the new logins, tries each, resolves the settings with them and starts Redis in the new way beside the running
   one. What fails here has stopped nothing, and is taken away.
2. PostgreSQL and Redis start anew, then the first agent's processes. In a trial of a whole release host her web app was
   away for about 16 seconds in all and Nora for about as long; the command says two minutes, to be on the safe side.
3. If the first agent does not come back well, all of it is put back.

It leaves one marked block in `.env` and keeps names, networks, volumes, data and addresses. PostgreSQL allows 360
connections from then on, enough for three agents. Each further one starts PostgreSQL anew once, and says so first.
Logins that you [made yourself](configuration.md#a-database-login-for-each-process) stay.

### Stopped in the middle

Whatever stops it, a lost connection or the host itself, there is one way back, and it looks at what is there. Run the
same `add` again: it puts the first agent back, then begins anew. Or run `nora instance alone`, which only puts it back.

| stopped while | the first agent then | what the way back takes away |
|---|---|---|
| it makes and tries the new logins | runs, on its old logins | the logins, the store's user, the schema's owner |
| PostgreSQL or Redis starts anew | runs, and waits for the server | also the number of connections and Redis' new start |
| its processes are replaced | **may be down, all of it** | also the lines in `.env`; every process that ran starts again |
| it waits for them to be well | runs, on its new logins | the same |
| it is on the way back | as in the row where the way back is | goes on with it |

`instances/.shared.json` notes what ran before and is the last thing to go. Do not delete it by hand.

**What you start yourself with the superuser's address** can still read every agent. The command names what is logged in that way.

## What an added agent has

`instances/<name>/` holds its `config.toml`, `policy.toml`, `identity.toml`, `secret.toml`, `data/`, `state/` with its
master key, and `seed.md`: its name and who it is, which the release's own first page is made with. Change these as you
change the first agent's, then run `nora instance up <name>`. What the web app can set is set there.
`.made/` is written anew each time.

- **Its containers** are the first agent's own definitions with other names, networks and files: `nora-tim-nora` and so on.
  Look at one with `docker logs nora-tim-nora`.
- **On the servers** it has the databases `nora_tim`, `nora_tim_kratos`, `nora_tim_keto` and `nora_tim_hydra`, the bucket
  `nora-tim-media` and the keys `nq-tim:*`, each with users that open nothing else.
- **It has none of** voice, calls, the computer, presence, analytics or social accounts, and no Telegram bridge.
- **The model that [checks what she learns](configuration.md)** is `[judge] model` in its `config.toml`, `nora-judge` until you change it.
  That is a name at the provider of whoever wrote Nora. `add` says so at its end, and so does the web app among the steps
  of setting up: until it names a model that answers, she learns nothing that has to be checked.

## Releases

A release brings the first agent up as always and then every other, each with a migration of its own database.
One that fails is told and holds up no other, and the deployment then counts as failed. Such an agent is
not tried on that release again until you ask with `nora instance up <name>`; what its step said is in
`failed/` beside the wrapper, or in `instances/.control/failed/`, and may hold secrets.

**A release older than these agents** knows nothing of them and refuses the settings they added to the first one. Before you
go back to one, delete the added agents and run `nora instance alone`.

**The migration is a step of its own** for an added agent always, and for the first one from the first `add` on. Its schema
belongs to a login that no process has: `nora_owner`, or `nora_tim_owner`.

| host | how the first agent's schema is migrated |
|---|---|
| one agent, either kind | Nora does it as she starts, as before |
| more than one, releases | the wrapper runs `nora migrate` with `NORA_OWNER_DATABASE_URL` before it replaces anything |
| more than one, Compose alone | `nora instance up` does it; use that in place of `docker compose up` after a build |

A migration that needs an extension PostgreSQL trusts to a superuser alone fails for such an owner: make the extension in
each database by hand first.

## When something shared is full or made anew

- **Connections.** Each added agent's logins hold at most 120 together, so a new agent fails by itself before it
  takes the first one's.
- **Redis' memory and the disk** are shared without a limit. One agent's backlog can stop every bridge from
  handing over; each keeps what it could not. `delete` tells how many keys an agent has.
- **A server you made anew by hand** has lost what joins it to the others. `list` says *CUT OFF*, and
  `nora instance up` joins it again.

## Logs, metrics and traces

Every line and span of an added agent carries `service.namespace` with its name; the first agent's carry none. Its
metrics are at `127.0.0.1:<port>`, by `docker port nora-tim-nora`: give your collector one more target and the
label `service.namespace`. The names stand in your own telemetry and in no public answer: the other agents are told
only to whoever looks after one.

## Somebody else's host

An added agent on AWS or Cloudflare would be one more stack with a database and a bucket of its own; `nora instance` is for Docker on one host.

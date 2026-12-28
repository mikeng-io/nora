---
class: operations
subject: how another agent is added beside the first on one host, looked after, stopped and deleted
owns:
  - "added agent: an instance made by `nora instance add`, whose folder is `instances/<name>/` of the runtime root and is its only register"
  - "preparing: the one time that the first agent is given logins of its own and the shared servers are made ready for others"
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
| `nora instance prepare` | [makes the first agent ready](#make-the-first-agent-ready-once) for others, once |
| `nora instance add tim --address https://tim.example` | adds one and prints its [set-up link](../design/system/connections.md#set-up-from-nothing); run again after a stop half way, it goes on |
| `nora instance list` | every agent with its address, by what runs |
| `nora instance up [tim]` | brings one, or every one, to the release that is installed |
| `nora instance stop tim` | stops one; it keeps all it holds |
| `nora instance eraser on`, `off` | makes the queue's login for [erasing a unit](erase-a-unit.md) and prints its password, or takes it away |
| `nora instance delete tim` | lists what a stopped one holds, asks for its name and deletes it; in a script, `--confirm tim` |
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

  Then do two things more, or `prepare` refuses or the next release leaves the added agents behind:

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

## Make the first agent ready, once

Every process of the first agent is PostgreSQL's superuser and the object store's root until you change that, and could
read any other agent. `nora instance prepare` changes it. Do it days before the first `add`, and see that she is well on it.

- **It says what it will do and asks.** It refuses, with nothing changed, while one of her processes is not well or would
  keep a server's own password, or while Redis still needs [its step](bridge-operations.md#before-redis-first-starts-with-its-loading-rights).
- **What stops:** PostgreSQL and Redis start anew, for some seconds each, then her own processes. With Compose alone the command
  starts those too. On a release host it ends with a request: run `DeployStack`, then the same command once more.
  Do it soon. `.env` has the new lines by then, so the next release that comes by itself switches her processes.
- **What stays:** names, networks, volumes, data and addresses. One marked block in `.env` is new, the server allows 360
  connections, enough for three agents, and Redis reads the other agents' users as it starts.
- Logins that you [made yourself](configuration.md#a-database-login-for-each-process) are used and stay.

**It only goes forward, and may be stopped anywhere.** Both logins work until all is done, so run the same command again:

| stopped, or failed | the first agent | do |
|---|---|---|
| it refused before anything | runs, untouched | mend what it names, run it again |
| the logins are made, `.env` has no block | runs on the old ones | run it again |
| `.env` has the block, PostgreSQL or Redis was starting anew | runs; the server may be down | run it again |
| her processes were being replaced, Compose alone | **some or all may be down** | run it again |
| her processes were being replaced by a deployment | **some or all may be down** | [settle the attempt](../../deploy/komodo/README.md#failure-and-recovery), `DeployStack`, run it again |
| `.env` has the block, on a release host | runs on the old ones **until the next deployment, also one that comes by itself** | `DeployStack`, run it again |
| it names one of her processes as not well | runs on the new ones, but for that one | mend it, run it again |
| it says that everything is ready | runs on the new ones | `nora instance add` |

Run it again too when `add` says that something is missing, such as connections for a fourth agent. That starts PostgreSQL
anew for all.

**The way back** is two steps, while no added agent is there. Take the marked block out of `.env`. Then start her processes anew: `DeployStack`,
or with Compose alone `nora instance up`. The unused logins, the connections and Redis do no harm and stay. A login
that you make later has to be given `CONNECT` on its database, which nobody has by itself any more.

**What you start yourself with the superuser's address** can still read every agent. The command names what is logged in that
way. A public door that you start yourself needs `instances/.neighbours` mounted at `/app/instances` to tell who else is here.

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

**A release older than `prepare`** knows neither the added agents nor the login of the object store. Before you go back to one,
delete the added agents and take [the way back](#make-the-first-agent-ready-once).

**The migration is a step of its own** for an added agent always, and for the first one once it is prepared. Its schema
belongs to a login that no process has: `nora_owner`, or `nora_tim_owner`.

| host | how the first agent's schema is migrated |
|---|---|
| not prepared, either kind | Nora does it as she starts, as before |
| prepared, releases | the wrapper runs `nora migrate` with `NORA_OWNER_DATABASE_URL` before it replaces anything |
| prepared, Compose alone | `nora instance up` does it; use that in place of `docker compose up` after a build |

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

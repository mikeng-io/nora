# nora-deploy: reference host notes

Host notes for the SKILL steps.

- A host login shell may be zsh, where an unquoted `$VAR` holding several args
  reaches the program as one. Use `bash -s` with a heredoc or `bash -c` to make
  the command interpreter explicit.
- On hosts with filtered DNS, a blocked domain may resolve to `0.0.0.0` and fail
  like a refused connection. `getent ahosts <domain>` against
  `dig +short <domain> @1.1.1.1` tells them apart; the fix is the operator's.
- Container python is `/app/.venv/bin/python`. `uv run` in the container
  installs dev extras over the live venv.

## Heredoc stdin

`ssh nora-host bash -s <<'EOF'` feeds the script on stdin, and the docker client
drains stdin whenever interactive is on, which `docker compose exec` has by
default (`-T` only drops the TTY), even when the container never reads it. The
exec swallows the REST OF THE SCRIPT and ssh exits 0: a validation can print `ok`
while nothing after it runs. Put `</dev/null` on every `docker compose exec`,
`docker exec -i` and `docker compose run` in a heredoc or piped script (`cp`,
`logs`, `up -d` and `inspect` measured harmless), and read the log for `VAL_RC=` /
`UP_RC=`, never the ssh rc alone.

## Lock

Every locked script runs as `ssh nora-host "$LOCK bash -s"` with
`LOCK='flock -o -E 75 -w 900 /tmp/nora-deploy.lock'`. `-o` closes the lock's
descriptor before the script runs, so nothing it starts can inherit the lock: an
inherited lock outlives the deploy in a long-lived child (a sandbox process, a
containerd shim), and every later deploy times out on a lock no deploy holds.
Exit 75 is a held lock. If no `docker build` or `docker compose up` is running
and `fuser -v /tmp/nora-deploy.lock` names a long-lived process, the lock
leaked from a script without `-o`: tell that process's owner; never kill it.

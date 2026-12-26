# Nora's own site accounts

The sandbox that holds the signed-in browser of Nora's X and LinkedIn accounts
([design](../../docs/design/social/accounts.md)). It is an sbx microVM with OpenCLI, one Chrome and
nothing else of hers. `nora-accounts` is the only thing that starts it; the release's
`social-bridge` container is the only thing that asks it for a read.

| file | what it is |
|---|---|
| `Dockerfile`, `chrome-policy.json` | the machine's image: Chrome and OpenCLI pinned, OpenCLI's extension put in by policy |
| `accountsd.py` | runs OpenCLI for the social bridge, one read at a time, and keeps Chrome up |
| `nora-accounts`, `nora-accounts.service` | the sandbox service on the host |

## Set up

Copy this folder to `~/nora-accounts` on the deploy host, at the commit of the release that runs
there. Then, as the user that ran `sbx login`, with user lingering on:

```bash
nora auth service                   # twice: SOCIAL_BRIDGE_* and ACCOUNTS_SANDBOX_* in secret.toml
echo "NORA_ACCOUNTS_SCREEN_IP=$(tailscale ip -4)" > ~/.config/nora-accounts.env
~/nora-accounts/nora-accounts build
systemctl --user link ~/nora-accounts/nora-accounts.service
systemctl --user enable --now nora-accounts
~/nora-accounts/nora-accounts screen-password && systemctl --user restart nora-accounts
~/nora-accounts/nora-accounts status      # sandbox=running answers=yes rules=complete
```

Then `[social.accounts] enabled = true` in `config.toml`: the next deployment runs the bridge and
Nora reads through it. `false` goes back to `[social] bridge_url`.

`NORA_ACCOUNTS_SCREEN_IP` is read when the machine is made. Without it no screen is published. The
screen (VNC, port 5903) is where the operator does what a site asks of a person.

## Look after it

- **It does not answer.** The bridge asks for one restart when the browser is silent twice, and the
  service starts it again when the machine is. `GET /health` at the bridge names the sandbox `ok`,
  `restarting`, `unavailable`, or `unknown` before the first read. By hand:
  `systemctl --user restart nora-accounts`, then `journalctl --user -u nora-accounts`.
- **A new Chrome or OpenCLI** comes with a release. Copy the folder again, `nora-accounts build`, stop the unit,
  `nora-accounts recreate`, start the unit. The profile is carried over. If it cannot be put back,
  its only copy stays in `~/.local/state/nora-accounts` and the command says so.
- **`save` and `load`** move a profile. The file holds live sessions: keep it on the host, mode
  0600, and delete it afterwards.
- **A site needs another address.** Add it to `EGRESS_ALLOW` in `nora-accounts`; every start adds
  what is missing.

Two browsers with one session look like a stolen session to a site, so never run this and another
browser on the same profile.

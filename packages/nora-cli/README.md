# nora-cli

The `nora` command without Nora's server. It runs [Nora](https://github.com/mikeng-io/nora) on
your computer with Docker Compose, and calls a Nora's API from any computer. It needs Python 3.11
or later on macOS or Linux; to run her it needs Docker too.

```bash
pipx install nora-cli        # or: uv tool install nora-cli
nora init                    # set her up in ~/.nora/instances/default
nora up                      # start her, and wait until she answers
```

| command | does |
|---|---|
| `nora init`, `up`, `down`, `status`, `logs`, `platform add`, `platform remove`, `upgrade`, `doctor` | run her on this computer |
| `nora login`, `logout` | sign this device in to a Nora, approved in your browser |
| `nora get`, `do` | read and change what her API offers |
| `nora mcp`, `mcp login`, `mcp logout` | serve what you allow of her to an outside model, as MCP tools |

`nora get` and `nora do` use this device's sign-in. For her private door they take the operator
credential from the environment variable `NORA_OPERATOR_TOKEN` alone; no file is read for it.

Commands that need her code or her database, such as `nora migrate`, are not here. They run inside
her container, and each says how when you try it.

Install it in an environment of its own, as `pipx` and `uv tool` do. The server's distribution
`nora` has the same command and the same modules, so the two cannot share one environment.

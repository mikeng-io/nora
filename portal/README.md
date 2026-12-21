# Portal

The signed-in web app: a static app that calls Nora's API on its own origin
([design](../docs/design/web/README.md), [ADR 0044](../docs/adr/0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md)).
The old portal in `../app/` stays until this one replaces it.

```bash
npm ci
npm run dev      # sample data, at http://127.0.0.1:5173
npm run check    # types from the contract, type check, tests
npm run build    # static files in dist/
```

## Types from the contract

`contract/v1.json` is the public door's contract document. After a change to a
public route, rewrite it from the repository root:

```bash
NORA_WRITE_PORTAL_CONTRACT=1 uv run pytest tests/web/test_portal_contract.py
```

`npm run contract` turns it into `src/api/contract.gen.ts`, which is not
committed. Routes still in review are typed in `src/api/pending.ts`, each
under its pull request, and move to the generated types when it merges.

## Data

Until sign-in is wired, every screen reads sample data in the contract's exact
shape (`src/api/sample.ts`) through the same client. `VITE_NORA_DATA=api`
sends the reads to the door instead; with `NORA_API` naming a door on this
machine, the dev server forwards `/v1` to it, so the browser still talks only
to its own origin.

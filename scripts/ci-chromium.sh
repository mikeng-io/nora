#!/usr/bin/env bash
# The Chromium of the browser tests, where tests/integration/test_web_browse_journey.py finds it.
# The web app's check in the browser takes the same one: portal/package.json pins playwright-core to this version.
# Arguments go to playwright's install, such as --with-deps.
set -euo pipefail
npx --yes playwright@1.63.0 install "$@" chromium

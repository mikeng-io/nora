#!/usr/bin/env bash
# The Chromium of the browser tests, where tests/integration/test_web_browse_journey.py finds it.
# Arguments go to playwright's install, such as --with-deps.
set -euo pipefail
npx --yes playwright@1.63.0 install "$@" chromium

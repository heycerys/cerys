#!/usr/bin/env bash
# Packaged-frontend smoke: build ui/dist, then drive it in headless Chromium.
set -euo pipefail
cd "$(dirname "$0")/.."
npm --prefix apps/cockpit/ui run build
node apps/cockpit/ui/tests/brain-forms.mjs
node apps/cockpit/ui/tests/planner.mjs
node apps/cockpit/ui/tests/care.mjs
node apps/cockpit/ui/tests/agents.mjs
node apps/cockpit/ui/tests/tasks.mjs
node apps/cockpit/ui/tests/words.mjs
node apps/cockpit/ui/tests/shell.mjs
node apps/cockpit/ui/tests/languages.mjs
node apps/cockpit/ui/tests/formatted.mjs
node apps/cockpit/ui/tests/activity.mjs
node apps/cockpit/ui/tests/council.mjs
python3 scripts/cockpit-ui-smoke.py

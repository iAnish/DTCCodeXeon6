#!/bin/sh
# Writes the browser-side runtime config from environment variables.
set -eu
cat > /usr/share/nginx/html/config.js <<CFG
window.FLEET_CONFIG = {
  apiBase: "${DASHBOARD_API_BASE:-/api/v1}",
  readApiKey: "${READ_API_KEY:-}",
  title: "${DASHBOARD_TITLE:-Fleet Insight}"
};
CFG

# Fleet Insight Dashboard

A browser dashboard for the whole fleet's health, packaged as an nginx Docker container. It reads the
**Fleet Insight server** (Intel® Xeon® 6 or Intel® Core™ Ultra) and updates live over Server-Sent
Events. Fleet managers, dispatchers and technicians can drill down from the fleet to a single
vehicle and run an AI diagnosis on the spot.

> Built for the tech talk **“From DTC Codes to Actionable Insights for Enterprise Vehicle Health
> Management with oneAPI”**, presented by **Anish Kumar** (Head of AI Practice, Zinier Technologies)
> at the **oneAPI DevSummit 2026, hosted by the UXL Foundation**, 1 December 2026 (virtual).
> [Session page](https://uxlfoundation.org/events/oneapi-devsummit-hosted-by-uxl-foundation-2026/#session-from-dtc-codes-to-actionable-insights-for-enterprise-vehicle-health-management-with-oneapi)

## What it shows

| View | Contents |
|---|---|
| **Fleet** (`#/`) | KPI tiles (vehicles, online, critical/warning/watch, average health, active DTCs, AI diagnoses, open work orders, last oneDAL batch time) · risk distribution (click to filter) · predicted failure modes · most common DTCs · **fleet signature map** (oneDAL PCA scatter, click a dot) · live event feed · sortable, filterable vehicle table with live RPM/speed/coolant/voltage |
| **Vehicle** (`#/vehicle/<VIN>`) | Health ring, risk, predicted failure mode and probabilities, anomaly score, remaining useful life, risk history · **AI diagnosis** panel (Gemma 2 9B: summary, urgency, safe-to-drive, root causes with evidence, actions by role, parts, labour, driver message, cited evidence, model/latency/tokens) · *Run AI diagnosis* and *Create work order* buttons · live gauges for every PID · DTC table with SAE definitions · freeze frame · trend charts (coolant, fuel trims, voltage, RPM, speed/load, MAF) for 15 min–24 h · diagnosis history |
| **Alerts** | Vehicles at warning/critical and the newest active codes |
| **AI diagnoses** | Every diagnosis with source (LLM or rule-based fallback), urgency and latency |
| **Work orders** | Drafts created from diagnoses; set status and assignee |
| **Platform** | CPU model and AI instruction sets (AMX, AVX-512…), Intel® Extension for Scikit-learn / oneDAL status and timings, LLM server status, talk details |

Plain HTML, CSS and JavaScript: no build step, no CDN and no external fonts, so it works on an
offline venue network. Charts are hand-written SVG (`html/charts.js`).

## Install

### Option A: with the server (one host)
From the repository root: `docker compose up -d --build`, then open `http://<host>:3000`.

### Option B: dashboard on its own
```bash
cd fleet-dashboard
cp .env.example .env
# edit .env: API_UPSTREAM=http://<server-ip>:8080   (and READ_API_KEY if the server sets one)
docker compose up -d --build
open http://localhost:3000
```
If `API_UPSTREAM` is a hostname that Docker's DNS can't resolve, set `NGINX_RESOLVER` to your DNS server.

### Option C: development without Docker
```bash
python3 dev_server.py --api http://localhost:8080 --port 3000
```
`dev_server.py` serves `html/` and proxies `/api/*` (including the SSE stream) to the API.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `API_UPSTREAM` | `http://api:8080` | Where nginx forwards `/api/` |
| `NGINX_RESOLVER` | `127.0.0.11` | DNS used to resolve `API_UPSTREAM` (Docker's embedded DNS by default) |
| `READ_API_KEY` | *(empty)* | Sent as `X-API-Key`; must match the server's `READ_API_KEY` if set. It is visible to anyone who can open the page. |
| `DASHBOARD_TITLE` | `Fleet Insight` | Title in the top bar |
| `DASHBOARD_PORT` | `3000` | Host port |

## How it works
* `nginx/default.conf.template`: static files, plus a reverse proxy for `/api/`. The SSE stream
  (`/api/v1/stream`) has buffering disabled and a 1-hour read timeout.
* `nginx/40-dashboard-config.sh` writes `config.js` from the environment when the container starts.
* `html/app.js`: hash router, API client, SSE handling and all the views.

## Software used
nginx 1.27 (alpine) · vanilla JavaScript (ES2020) · SVG. No third-party JS libraries.

## Troubleshooting
* **“Reconnecting” badge**: the SSE stream is blocked. Check that any proxy in front of nginx doesn't
  buffer `text/event-stream`. The vehicle page falls back to polling while a diagnosis runs.
* **“Could not load this view – Bad Gateway … could not reach the API at …”** (HTTP 502): the
  browser reached nginx, but nginx can't reach `API_UPSTREAM`. An SSH tunnel to port 3000 is not the
  cause. Find out why:
  ```bash
  docker exec fleet-dashboard printenv API_UPSTREAM
  docker logs --tail 20 fleet-dashboard 2>&1 | grep -i upstream
  docker ps --format 'table {{.Names}}\t{{.Networks}}\t{{.Ports}}'
  ```
  | nginx log says | Cause | Fix |
  |---|---|---|
  | `api could not be resolved` | Dashboard and API were started as **separate compose projects**, so they are on different Docker networks | Run both from the repository root (`docker compose down` in each folder, then `docker compose up -d --build` at the root), or join the networks: `docker network connect fleet-insight_default fleet-dashboard` |
  | `connect() failed (111: Connection refused)` | `API_UPSTREAM` points at `localhost`, or at a host where nothing listens | The API runs on this host outside the dashboard's network: set `API_UPSTREAM=http://host.docker.internal:8080` in `.env`, then `docker compose up -d` (the API must listen on `0.0.0.0`) |
  | `No route to host` / `timed out` | Host firewall blocks the Docker bridge | Allow it, or use the Python server below |
  
  With the API on the same machine, the simplest alternative is the Python server, with no
  Docker at all: `python3 dev_server.py --api http://127.0.0.1:8080 --port 3000`.
* **No vehicles**: start the Android app, or run `xeon6-server/tools/fleet_simulator.py`.

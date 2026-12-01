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

## Share the dashboard publicly with ngrok

[ngrok](https://ngrok.com) gives the dashboard a public HTTPS address without opening any inbound
port: the ngrok agent on your server makes an outbound connection, and ngrok's edge forwards visitors
through it. This is useful when the server sits in a private network (for example a Xeon 6 you reach
over an SSH tunnel) and other people need to open the dashboard during the talk.

Only the dashboard port (**3000**) needs to be exposed. nginx (or `dev_server.py`) proxies `/api`
and the live event stream to the API, so the browser needs nothing else.

> **Protect it.** Anyone with the link can see the fleet and trigger actions (diagnose, retrain,
> work orders). `READ_API_KEY` does not help here, because the dashboard hands it to every browser in
> `config.js`. Use ngrok's Basic Auth policy (step 4) for anything beyond a short demo.

**1. Account and token.** Sign up at <https://dashboard.ngrok.com>, then copy your authtoken from
*Getting Started → Your Authtoken*.

**2. Install the agent on the machine that runs the dashboard** (the Xeon 6 server, or the AI PC):
* **Ubuntu / Debian** (Xeon 6, Core Ultra on Linux):
  ```bash
  curl -sSL https://ngrok-agent.s3.amazonaws.com/ngrok.asc \
    | sudo tee /etc/apt/trusted.gpg.d/ngrok.asc >/dev/null \
    && echo "deb https://ngrok-agent.s3.amazonaws.com buster main" \
    | sudo tee /etc/apt/sources.list.d/ngrok.list \
    && sudo apt update && sudo apt install ngrok
  ```
* **Windows 11** (Core Ultra AI PC): install *ngrok* from the Microsoft Store, or download the zip from
  <https://download.ngrok.com> and unpack `ngrok.exe` into a folder on your PATH.
* **Docker, nothing installed** (Linux host): see step 6.

**3. Save the token once:**
```bash
ngrok config add-authtoken <YOUR_AUTHTOKEN>
```

**4. Start the tunnel** with a username and password. Edit the password in
`fleet-dashboard/ngrok/basic-auth.yml` first, then, from the repository root:
```bash
ngrok http 3000 --traffic-policy-file fleet-dashboard/ngrok/basic-auth.yml
```
ngrok prints a *Forwarding* line such as `https://<random-name>.ngrok-free.app -> http://localhost:3000`.
Share that HTTPS address; the browser asks for the username and password once.
For a quick test without a password: `ngrok http 3000`.

**5. Keep the same address** (recommended for the talk, so the link on your slide keeps working):
reserve a free static domain under *Domains* in the ngrok dashboard, then
```bash
ngrok http 3000 --url https://<your-reserved-domain> --traffic-policy-file fleet-dashboard/ngrok/basic-auth.yml
```

**6. Run it in the background on the server**, so it survives closing your SSH session:
```bash
# with tmux
tmux new -d -s ngrok 'ngrok http 3000 --url https://<your-reserved-domain> --traffic-policy-file fleet-dashboard/ngrok/basic-auth.yml'
# or as a Docker container (host networking, so localhost:3000 is the dashboard)
docker run -d --name fleet-ngrok --restart unless-stopped --net=host \
  -e NGROK_AUTHTOKEN=<YOUR_AUTHTOKEN> -v "$PWD/fleet-dashboard/ngrok:/policy:ro" \
  ngrok/ngrok:latest http 3000 --url https://<your-reserved-domain> --traffic-policy-file /policy/basic-auth.yml
```
On Windows, run the step 4/5 command in its own PowerShell window next to the three Fleet Insight
windows (`ngrok.exe http 3000 --traffic-policy-file fleet-dashboard\ngrok\basic-auth.yml`).

**7. Check and stop.** The agent's local inspector at <http://127.0.0.1:4040> lists every request
(useful to see whether `/api/v1/stream` is connected). Stop with Ctrl+C, `tmux kill-session -t ngrok`
or `docker rm -f fleet-ngrok`; the public address stops working at once.

**Notes**
* Run ngrok on the server rather than on your laptop at the end of an SSH tunnel; otherwise
  every visitor's traffic goes through your laptop and stops when the tunnel closes.
* On the free plan, visitors may first see an ngrok warning page; they click *Visit Site* once.
* The live updates (Server-Sent Events) work through ngrok; nothing else needs configuring.
* **Android app over the internet (optional):** set `INGEST_API_KEY` on the server, start a second
  endpoint for the API (`ngrok http 8080`, or use a second reserved domain) and enter that HTTPS
  address and key in the app's settings. How many endpoints you can run at once depends on your
  ngrok plan.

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
* **ngrok shows 502 / "failed to establish a connection to the upstream"**: nothing answers on
  port 3000 on the machine running ngrok. Check `curl -I http://localhost:3000` there first.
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
  | `api could not be resolved` | Dashboard and API were started as **separate compose projects**, so they are on different Docker networks | Join the server's network: `docker compose -f docker-compose.yml -f docker-compose.join-server.yml up -d` (survives restarts), or run both from the repository root |
  | `connect() failed (111: Connection refused)` | `API_UPSTREAM` points at `localhost`, or at a host where nothing listens | The API runs on this host outside the dashboard's network: set `API_UPSTREAM=http://host.docker.internal:8080` in `.env`, then `docker compose up -d` (the API must listen on `0.0.0.0`) |
  | `No route to host` / `timed out`, or `host.docker.internal` refused while `curl localhost:8080` works on the host | The API listens on `127.0.0.1` only (e.g. `uvicorn` without `--host 0.0.0.0`), or the host firewall blocks the Docker bridge | API in Docker: use `docker-compose.join-server.yml`. API outside Docker: restart it with `--host 0.0.0.0`, or use the Python server below |
  
  With the API on the same machine, the simplest alternative is the Python server, with no
  Docker at all: `python3 dev_server.py --api http://127.0.0.1:8080 --port 3000`.
* **No vehicles**: start the Android app, or run `xeon6-server/tools/fleet_simulator.py`.

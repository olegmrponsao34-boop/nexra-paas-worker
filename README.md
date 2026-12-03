# nexra-paas-worker

Free-tier worker for the Nexra stack: one process that exposes an HTTP health
surface and pings the VDS every 5 minutes, plus a GitHub Actions watchdog that
keeps a sleeping PaaS instance awake.

No dependencies. Python 3.11+ stdlib only. ~25 MB RSS, so it fits Render's
free 512 MB / 0.1 CPU instance with room to spare.

## What it does

| Surface | Purpose |
|---|---|
| `GET /health` | 200 while the process is alive; used by Render/Fly health checks |
| `GET /status` | uptime, per-target latency, last 60 results, counters |
| `GET /ping` | force one keepalive round immediately |
| `GET /` | HTML dashboard, auto-refresh every 30 s |
| cron thread | every `KEEPALIVE_INTERVAL` (300 s) GETs every `KEEPALIVE_TARGETS` URL |

Targets come from `KEEPALIVE_TARGETS` (comma-separated). On Render,
`RENDER_EXTERNAL_URL` is picked up automatically and the worker self-pings its
own `/health`, which keeps the free instance out of the 15-minute idle
spin-down without any external service.

## Deploy: Render (free, no card)

**One click:** <https://render.com/deploy?repo=https://github.com/olegmrponsao34-boop/nexra-paas-worker>

Render reads `render.yaml`, builds the Dockerfile, and gives a
`https://nexra-paas-worker.onrender.com` URL on the free plan:
512 MB RAM, 0.1 CPU, 750 instance-hours/month, spins down after 15 min idle
(neutralized by the self-ping + the Actions watchdog).

Manual equivalent: New → Web Service → connect this repo → Runtime Docker →
Plan Free → Health check path `/health`.

After the first deploy, set the repo variable so the watchdog also pings the
service from outside Render:

```bash
gh variable set WORKER_URL --body "https://nexra-paas-worker.onrender.com/health"
```

## Deploy: Fly.io (cardless = 7 days)

```bash
fly auth signup          # no card, $1 credit, expires after 7 days
fly launch --no-deploy --copy-config --name nexra-paas-worker
fly deploy --ha=false    # 1 machine, 256 MB, ~$2.19/30d billed from the $1
```

Fly's cardless credit is a trial, not a home. With a card the Free plan gives
$5/month, but then it is not card-free anymore.

## Deploy: anywhere else

```bash
PORT=8080 KEEPALIVE_TARGETS=http://91.92.43.202:18443/health python3 worker.py
# or
docker build -t nexra-paas-worker . && docker run -p 8080:8080 nexra-paas-worker
```

`Procfile` covers Heroku-style runners. `fly.toml` is ready for Fly.

## Watchdog (works today, no PaaS account)

`.github/workflows/keepalive.yml` runs every 5 minutes, pings the VDS and the
worker, and force-pushes a fresh `status.json` + `index.html` to `gh-pages`:

- status page: <https://olegmrponsao34-boop.github.io/nexra-paas-worker/>
- machine-readable: <https://olegmrponsao34-boop.github.io/nexra-paas-worker/status.json>

The workflow is also what keeps a Render free instance awake if the in-process
self-ping is not enough (restart, cold start, etc.).

## Config

| Env | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | listen port |
| `KEEPALIVE_TARGETS` | empty | comma-separated URLs |
| `KEEPALIVE_INTERVAL` | `300` | seconds between rounds (min 30) |
| `KEEPALIVE_TIMEOUT` | `15` | per-request timeout |
| `KEEPALIVE_TOKEN` | empty | optional `X-Keepalive-Token` header |
| `SELF_URL` | `RENDER_EXTERNAL_URL` | public URL of the worker, adds `/health` to targets |

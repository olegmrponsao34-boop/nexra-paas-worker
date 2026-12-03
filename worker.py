#!/usr/bin/env python3
"""Nexra PaaS worker: public health surface + keepalive scheduler.

Runs on any container host that gives a $PORT (Render free, Fly, Koyeb,
Railway, a VPS). Stdlib only: no pip install, ~25 MB RSS.

Endpoints:
    GET /          -> HTML dashboard
    GET /health    -> 200 {"ok": true, ...} (always, if the process is up)
    GET /status    -> full state: uptime, counters, per-target history
    GET /ping      -> force one keepalive round now, returns the result

Env:
    PORT                  listen port (default 8080)
    KEEPALIVE_TARGETS     comma-separated URLs pinged every interval
    KEEPALIVE_INTERVAL    seconds between rounds (default 300)
    KEEPALIVE_TIMEOUT     per-request timeout seconds (default 15)
    KEEPALIVE_TOKEN       optional X-Keepalive-Token header value
    SELF_URL              optional public URL of this worker; adds it to targets
    RENDER_EXTERNAL_URL   set automatically by Render; used as SELF_URL
"""
from __future__ import annotations

import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
START = time.time()
START_ISO = datetime.now(timezone.utc).isoformat(timespec="seconds")

PORT = int(os.environ.get("PORT", "8080"))
INTERVAL = max(30, int(os.environ.get("KEEPALIVE_INTERVAL", "300")))
TIMEOUT = float(os.environ.get("KEEPALIVE_TIMEOUT", "15"))
TOKEN = os.environ.get("KEEPALIVE_TOKEN", "").strip()
SELF_URL = (os.environ.get("SELF_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip()

_raw_targets = [t.strip() for t in os.environ.get("KEEPALIVE_TARGETS", "").split(",") if t.strip()]
if SELF_URL:
    _raw_targets.insert(0, SELF_URL.rstrip("/") + "/health")

# de-dupe, keep order
TARGETS: list[str] = []
for _t in _raw_targets:
    if _t not in TARGETS:
        TARGETS.append(_t)

LOCK = threading.Lock()
STATE: dict[str, dict] = {
    t: {
        "url": t,
        "ok": None,
        "http": None,
        "ms": None,
        "ts": None,
        "ts_iso": None,
        "error": None,
        "ok_total": 0,
        "fail_total": 0,
        "streak": 0,
        "history": [],  # last 60 results
    }
    for t in TARGETS
}
ROUNDS = {"started": 0, "finished": 0, "last_ts": None, "last_ok": None}
STOP = threading.Event()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ping(url: str) -> dict:
    t0 = time.time()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"nexra-paas-worker/{VERSION}",
            "Accept": "application/json, text/plain, */*",
            **({"X-Keepalive-Token": TOKEN} if TOKEN else {}),
        },
        method="GET",
    )
    code = None
    err = None
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            code = r.status
            r.read(4096)
    except urllib.error.HTTPError as e:
        code = e.code
        err = f"HTTP {e.code}"
    except Exception as e:  # noqa: BLE001 - any network error is a failed ping
        err = f"{type(e).__name__}: {str(e)[:180]}"
    ms = int((time.time() - t0) * 1000)
    ok = code is not None and 200 <= code < 400
    return {"ok": ok, "http": code, "ms": ms, "error": err, "ts": int(t0), "ts_iso": _now_iso()}


def record(url: str, res: dict) -> None:
    with LOCK:
        st = STATE[url]
        st.update({k: res[k] for k in ("ok", "http", "ms", "ts", "ts_iso", "error")})
        if res["ok"]:
            st["ok_total"] += 1
            st["streak"] = st["streak"] + 1 if st["streak"] >= 0 else 1
        else:
            st["fail_total"] += 1
            st["streak"] = st["streak"] - 1 if st["streak"] <= 0 else -1
        st["history"].append({"ts": res["ts"], "ok": res["ok"], "http": res["http"], "ms": res["ms"]})
        del st["history"][:-60]


def round_once() -> None:
    with LOCK:
        ROUNDS["started"] += 1
    results = {}
    for url in TARGETS:
        results[url] = ping(url)
        record(url, results[url])
    all_ok = all(r["ok"] for r in results.values()) if results else None
    with LOCK:
        ROUNDS["finished"] += 1
        ROUNDS["last_ts"] = int(time.time())
        ROUNDS["last_ok"] = all_ok
    failed = [u for u, r in results.items() if not r["ok"]]
    print(json.dumps({
        "event": "keepalive",
        "round": ROUNDS["finished"],
        "ok": all_ok,
        "targets": {u: {"ok": r["ok"], "http": r["http"], "ms": r["ms"], "error": r["error"]} for u, r in results.items()},
        "failed": failed,
    }), flush=True)


def scheduler() -> None:
    # first round after 10 s so the port is up and Render finishes its health check
    if STOP.wait(10):
        return
    while not STOP.is_set():
        try:
            round_once()
        except Exception as e:  # noqa: BLE001 - never kill the scheduler
            print(json.dumps({"event": "scheduler_error", "error": f"{type(e).__name__}: {e}"}), flush=True)
        if STOP.wait(INTERVAL):
            return


def snapshot() -> dict:
    with LOCK:
        targets = {u: {k: v for k, v in st.items() if k != "history"} for u, st in STATE.items()}
        return {
            "service": "nexra-paas-worker",
            "version": VERSION,
            "ok": True,
            "started_iso": START_ISO,
            "uptime_s": int(time.time() - START),
            "now": _now_iso(),
            "hostname": socket.gethostname(),
            "interval_s": INTERVAL,
            "targets": targets,
            "rounds": dict(ROUNDS),
            "history": {u: st["history"] for u, st in STATE.items()},
        }


DASH = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="30">
<title>nexra paas worker</title>
<style>
:root{color-scheme:dark}
body{margin:0;background:#0b0d10;color:#d6d9de;font:14px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace}
main{max-width:860px;margin:0 auto;padding:32px 20px}
h1{font-size:18px;font-weight:600;margin:0 0 4px}
.sub{color:#7d8590;font-size:12px;margin-bottom:24px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:24px}
.card{background:#12161b;border:1px solid #21262d;border-radius:8px;padding:12px}
.k{color:#7d8590;font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.v{font-size:22px;margin-top:4px}
table{width:100%;border-collapse:collapse;background:#12161b;border:1px solid #21262d;border-radius:8px;overflow:hidden}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid #21262d;font-size:12px;word-break:break-all}
th{color:#7d8590;font-weight:500}
tr:last-child td{border-bottom:0}
.ok{color:#3fb950}.bad{color:#f85149}.idle{color:#8b949e}
.foot{color:#484f58;font-size:11px;margin-top:18px}
</style></head><body><main>
<h1>nexra paas worker</h1>
<div class="sub">health surface + keepalive scheduler &middot; auto-refresh 30s</div>
<div class="grid">
  <div class="card"><div class="k">status</div><div class="v ok">up</div></div>
  <div class="card"><div class="k">uptime</div><div class="v" id="up">-</div></div>
  <div class="card"><div class="k">interval</div><div class="v" id="iv">-</div></div>
  <div class="card"><div class="k">rounds</div><div class="v" id="rd">-</div></div>
</div>
<table><thead><tr><th>target</th><th>state</th><th>http</th><th>ms</th><th>last</th></tr></thead><tbody id="rows"></tbody></table>
<div class="foot" id="foot"></div>
<script>
const fmt=s=>s<120?s+"s":Math.floor(s/60)+"m "+s%60+"s";
async function tick(){
  try{
    const r=await fetch('/status',{cache:'no-store'});const d=await r.json();
    document.getElementById('up').textContent=fmt(d.uptime_s);
    document.getElementById('iv').textContent=d.interval_s+'s';
    document.getElementById('rd').textContent=d.rounds.finished;
    const tb=document.getElementById('rows');tb.innerHTML='';
    for(const [u,t] of Object.entries(d.targets)){
      const tr=document.createElement('tr');
      const cls=t.ok===true?'ok':(t.ok===false?'bad':'idle');
      const state=t.ok===true?'ok':(t.ok===false?'fail':'pending');
      tr.innerHTML='<td>'+u+'</td><td class="'+cls+'">'+state+'</td><td>'+(t.http??'-')+'</td><td>'+(t.ms??'-')+'</td><td>'+(t.ts_iso??'-')+'</td>';
      tb.appendChild(tr);
    }
    document.getElementById('foot').textContent='pid '+d.pid+' · '+d.hostname+' · started '+d.started_iso+' · '+d.now;
  }catch(e){document.getElementById('foot').textContent='status fetch failed: '+e;}
}
tick();setInterval(tick,30000);
</script></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"nexra-paas-worker/{VERSION}"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode(), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/health":
            self._json(200, {"ok": True, "service": "nexra-paas-worker", "uptime_s": int(time.time() - START)})
        elif path == "/status":
            self._json(200, snapshot())
        elif path == "/ping":
            try:
                round_once()
                self._json(200, {"ok": True, "rounds": ROUNDS["finished"], "targets": {u: {k: v for k, v in STATE[u].items() if k != "history"} for u in TARGETS}})
            except Exception as e:  # noqa: BLE001
                self._json(500, {"ok": False, "error": f"{type(e).__name__}: {e}"})
        elif path == "/":
            self._send(200, DASH.encode(), "text/html; charset=utf-8")
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_HEAD(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()


def main() -> int:
    print(json.dumps({
        "event": "start",
        "version": VERSION,
        "port": PORT,
        "targets": TARGETS,
        "interval_s": INTERVAL,
        "interval_override": INTERVAL != int(os.environ.get("KEEPALIVE_INTERVAL", "300")),
    }), flush=True)

    threading.Thread(target=scheduler, name="keepalive", daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    srv.request_queue_size = 64

    def _stop(signum, frame):  # noqa: ARG001
        STOP.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _stop)
        except Exception:  # noqa: BLE001 - Windows/threaded contexts
            pass

    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

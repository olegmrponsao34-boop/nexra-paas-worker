#!/usr/bin/env python3
"""One keepalive round for GitHub Actions. Writes public/status.json + index.html."""
from __future__ import annotations

import html
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

VDS_URL = os.environ.get("VDS_URL", "http://91.92.43.202:18443/health").strip()
WORKER_URL = os.environ.get("WORKER_URL", "").strip()
TIMEOUT = float(os.environ.get("PING_TIMEOUT", "20"))

TARGETS = [("vds", VDS_URL)]
if WORKER_URL:
    TARGETS.append(("worker", WORKER_URL))


def ping(url: str) -> dict:
    t0 = time.time()
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "nexra-keepalive/1.0", "Accept": "application/json, */*"},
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
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {str(e)[:200]}"
    return {
        "ok": code is not None and 200 <= code < 400,
        "http": code,
        "ms": int((time.time() - t0) * 1000),
        "error": err,
    }


def build_html(status: dict) -> str:
    rows = []
    for name, t in status["targets"].items():
        cls = "ok" if t["ok"] else "bad"
        state = "ok" if t["ok"] else "fail"
        rows.append(
            f"<tr><td>{html.escape(name)}</td><td>{html.escape(t['url'])}</td>"
            f"<td class='{cls}'>{state}</td><td>{t['http'] if t['http'] is not None else '-'}</td>"
            f"<td>{t['ms']} ms</td><td>{html.escape(t['error'] or '')}</td></tr>"
        )
    checked = status["checked_at"]
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="120">
<title>nexra keepalive</title>
<style>
:root{{color-scheme:dark}}
body{{margin:0;background:#0b0d10;color:#d6d9de;font:14px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace}}
main{{max-width:900px;margin:0 auto;padding:36px 20px}}
h1{{font-size:18px;margin:0 0 4px;font-weight:600}}
.sub{{color:#7d8590;font-size:12px;margin-bottom:24px}}
.banner{{padding:14px 16px;border-radius:8px;margin-bottom:20px;font-size:13px}}
.up{{background:#0d2818;border:1px solid #1f6f3f;color:#3fb950}}
.down{{background:#2d1214;border:1px solid #6e2a2e;color:#f85149}}
table{{width:100%;border-collapse:collapse;background:#12161b;border:1px solid #21262d;border-radius:8px;overflow:hidden}}
th,td{{text-align:left;padding:10px 12px;border-bottom:1px solid #21262d;font-size:12px;word-break:break-all}}
th{{color:#7d8590;font-weight:500}}
tr:last-child td{{border-bottom:0}}
.ok{{color:#3fb950}}.bad{{color:#f85149}}
.foot{{color:#484f58;font-size:11px;margin-top:18px}}
</style></head><body><main>
<h1>nexra keepalive</h1>
<div class="sub">github actions &middot; every 5 min &middot; this page is rewritten on each run</div>
<div class="banner {'up' if status['all_ok'] else 'down'}">
{'all targets healthy' if status['all_ok'] else 'one or more targets are down'} &middot; {html.escape(checked)}
</div>
<table><thead><tr><th>name</th><th>url</th><th>state</th><th>http</th><th>latency</th><th>error</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<div class="foot">run {html.escape(str(status['run_id']))} &middot; {html.escape(status['repo'])} &middot; rss-free watchdog</div>
</main></body></html>"""


def main() -> int:
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds")
    targets = {}
    for name, url in TARGETS:
        res = ping(url)
        targets[name] = {"url": url, **res}
        print(f"{name:8s} {url} -> http={res['http']} ok={res['ok']} {res['ms']}ms {res['error'] or ''}")

    status = {
        "service": "nexra-keepalive",
        "checked_at": checked,
        "checked_ts": int(time.time()),
        "run_id": os.environ.get("GITHUB_RUN_ID", "local"),
        "repo": os.environ.get("GITHUB_REPOSITORY", "local"),
        "all_ok": all(t["ok"] for t in targets.values()),
        "targets": targets,
    }
    out = Path("public")
    out.mkdir(exist_ok=True)
    (out / "status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
    (out / "index.html").write_text(build_html(status), encoding="utf-8")
    print(json.dumps(status))
    if not status["all_ok"]:
        print("::error title=keepalive::one or more targets failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

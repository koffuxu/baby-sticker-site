#!/usr/bin/env python3
"""Deploy baby-sticker site to Cloudflare Pages (advanced mode _worker.js) + D1.

独立项目 kf-sticker + 独立 D1 kf-sticker-db，不碰 kf-redeem / 星选桥接。
WORKER_TOKEN / ADMIN_TOKEN 首次生成后存 .secrets.local.json（600，已 gitignore），
只经 HTTPS 请求体写入 Cloudflare secret，绝不打印。
用法: python3 deploy.py
"""
import json, os, secrets, sys, urllib.request, urllib.error, uuid
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request

ACCOUNT = "5cd5d9e957f761f2172272b54fdd4dea"
PROJECT = "kf-sticker"
DB_NAME = "kf-sticker-db"
BASE = "https://api.cloudflare.com/client/v4"
HERE = os.path.dirname(os.path.abspath(__file__))
SECRETS_FILE = os.path.join(HERE, ".secrets.local.json")
COMPAT = "2026-12-13"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")


def open_req(req, timeout=120, allow_error=False):
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = None
        if allow_error and parsed is not None:
            return parsed
        print(f"HTTP {e.code}: {body[:600]}", file=sys.stderr)
        raise SystemExit(2)


def cf_json(method, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    add_surrogate_to_request(req, "custom.cloudflare", allowed_hosts=["api.cloudflare.com"])
    return open_req(req, allow_error=True)


def load_secrets():
    if os.path.exists(SECRETS_FILE):
        with open(SECRETS_FILE) as f:
            return json.load(f)
    s = {"WORKER_TOKEN": secrets.token_hex(32), "ADMIN_TOKEN": secrets.token_hex(32)}
    with open(SECRETS_FILE, "w") as f:
        json.dump(s, f)
    os.chmod(SECRETS_FILE, 0o600)
    print("secrets generated -> .secrets.local.json (600)")
    return s


def main():
    sec = load_secrets()

    # 1. D1
    r = cf_json("GET", f"/accounts/{ACCOUNT}/d1/database?per_page=100")
    db_id = next((d["uuid"] for d in (r.get("result") or []) if d.get("name") == DB_NAME), None)
    if not db_id:
        r = cf_json("POST", f"/accounts/{ACCOUNT}/d1/database", {"name": DB_NAME})
        if not r.get("success"):
            print("D1 create failed:", json.dumps(r.get("errors"))[:400]); raise SystemExit(2)
        db_id = r["result"]["uuid"]; print("D1 created:", DB_NAME)
    else:
        print("D1 exists:", DB_NAME)
    with open(os.path.join(HERE, "schema.sql")) as f:
        schema = f.read()
    for stmt in [s.strip() for s in schema.split(";") if s.strip()]:
        r = cf_json("POST", f"/accounts/{ACCOUNT}/d1/database/{db_id}/query", {"sql": stmt})
        if not r.get("success"):
            print("schema failed:", json.dumps(r.get("errors"))[:400]); raise SystemExit(2)
    print("schema ok")

    # 2. Pages project
    r = cf_json("GET", f"/accounts/{ACCOUNT}/pages/projects/{PROJECT}")
    if not r.get("success"):
        r = cf_json("POST", f"/accounts/{ACCOUNT}/pages/projects",
                    {"name": PROJECT, "production_branch": "main"})
        if not r.get("success"):
            print("project create failed:", json.dumps(r.get("errors"))[:400]); raise SystemExit(2)
        print("project created:", PROJECT)
    else:
        print("project exists:", PROJECT)
    subdomain = r["result"].get("subdomain")
    print("subdomain:", subdomain)

    # 3. Bindings + secrets
    def cfg():
        return {
            "compatibility_date": COMPAT,
            "env_vars": {
                "WORKER_TOKEN": {"type": "secret_text", "value": sec["WORKER_TOKEN"]},
                "ADMIN_TOKEN": {"type": "secret_text", "value": sec["ADMIN_TOKEN"]},
            },
            "d1_databases": {"DB": {"id": db_id}},
        }
    r = cf_json("PATCH", f"/accounts/{ACCOUNT}/pages/projects/{PROJECT}",
                {"deployment_configs": {"production": cfg(), "preview": cfg()}})
    if not r.get("success"):
        print("config patch failed:", json.dumps(r.get("errors"))[:600]); raise SystemExit(2)
    print("bindings + secrets set")

    # 4. Deploy _worker.js (advanced mode, empty manifest)
    with open(os.path.join(HERE, "site", "_worker.js"), "rb") as fh:
        worker_code = fh.read()
    inner_boundary = "----cfworker" + uuid.uuid4().hex
    inner = b"".join([
        f"--{inner_boundary}\r\nContent-Disposition: form-data; name=\"metadata\"\r\n\r\n".encode(),
        json.dumps({"main_module": "_worker.js", "compatibility_date": COMPAT}).encode(),
        f"\r\n--{inner_boundary}\r\nContent-Disposition: form-data; name=\"_worker.js\"; filename=\"_worker.js\"\r\nContent-Type: application/javascript+module\r\n\r\n".encode(),
        worker_code,
        f"\r\n--{inner_boundary}--\r\n".encode(),
    ])
    outer_boundary = "----cf" + uuid.uuid4().hex
    parts = [
        f"--{outer_boundary}\r\nContent-Disposition: form-data; name=\"manifest\"\r\n\r\n{{}}\r\n".encode(),
        f"--{outer_boundary}\r\nContent-Disposition: form-data; name=\"branch\"\r\n\r\nmain\r\n".encode(),
        f"--{outer_boundary}\r\nContent-Disposition: form-data; name=\"_worker.bundle\"; filename=\"_worker.bundle\"\r\nContent-Type: multipart/form-data; boundary={inner_boundary}\r\n\r\n".encode(),
        inner,
        f"\r\n--{outer_boundary}--\r\n".encode(),
    ]
    req = urllib.request.Request(
        BASE + f"/accounts/{ACCOUNT}/pages/projects/{PROJECT}/deployments",
        data=b"".join(parts), method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={outer_boundary}"})
    add_surrogate_to_request(req, "custom.cloudflare", allowed_hosts=["api.cloudflare.com"])
    r = open_req(req)
    res = r["result"]
    print("deployment:", res.get("id"), res.get("url"),
          res.get("latest_stage", {}).get("status"), res.get("environment"))
    print("SITE_URL https://" + str(subdomain))


if __name__ == "__main__":
    main()

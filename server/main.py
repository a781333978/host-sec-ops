"""本机服务：只监听 127.0.0.1，接口需带 X-Auth-Token。"""
import argparse
import base64
import binascii
import hmac
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "server"
    import server  # noqa: F401

from . import cloud, cmdb, exporter, ledger, linkage, migration, views
from .common import UserError, check_day, now, valid_ip
from .db import Store
from .service import Service

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
MAX_BODY = 200 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def base_dir():
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/HostSecOps")
    return os.path.expanduser("~/.local/share/HostSecOps")


class App:
    """prod / test 两套完全独立的数据目录；--data-dir 可指定其他位置。"""

    def __init__(self, data_dir=None, token=None):
        self.token = token or secrets.token_urlsafe(32)
        self.base = data_dir or base_dir()
        os.makedirs(self.base, mode=0o700, exist_ok=True)
        self.flag = os.path.join(self.base, "profile")
        self.profile = "prod"
        if os.path.exists(self.flag):
            with open(self.flag) as f:
                self.profile = "test" if f.read().strip() == "test" else "prod"
        self.lock = threading.RLock()
        self._load()

    def _load(self):
        self.store = Store(os.path.join(self.base, self.profile))
        self.service = Service(self.store)

    def switch(self, profile):
        if profile not in ("prod", "test"):
            raise UserError("未知的数据环境")
        with self.lock:
            with open(self.flag, "w") as f:
                f.write(profile)
            self.store.close()
            self.profile = profile
            self._load()

    # ---- GET ----
    def get(self, path, q):
        st = self.store
        if path == "/api/home":
            return dict(self.service.home(q.get("day"), q.get("period")), profile=self.profile)
        if path == "/api/ledger/archived":
            return {"rows": ledger.archived(st)}
        if path == "/api/reasons":
            return ledger.reasons(st)
        if path == "/api/view":
            v = q.get("view", "")
            if v not in views.VIEWS:
                raise UserError("没有这个列表")
            rows, opts = views.query(st, v, q.get("q"), json.loads(q.get("filters") or "{}"), q.get("type"))
            page, size = max(int(q.get("page") or 0), 0), 100
            keep = [c["k"] for c in views.VIEWS[v]["cols"]] + ["id"]
            return {"cols": views.VIEWS[v]["cols"], "filters": opts, "total": len(rows), "page": page, "size": size,
                    "rows": [{k: r.get(k) for k in keep} for r in rows[page * size:(page + 1) * size]]}
        if path == "/api/cmdb":
            n = {r["asset_type"]: r["n"] for r in st.rows("SELECT asset_type,COUNT(*) n FROM cmdb_assets GROUP BY asset_type")}
            return {"types": [{"type": t, "count": n[t]} for t in cmdb.TYPES if t in n],
                    "counts": {"blind": len(linkage.blind_onprem(st)), "blind_cloud": len(linkage.blind_cloud(st)),
                               "shadow": len(linkage.shadow(st)), "mismatch": len(linkage.mismatch(st))},
                    "cloud_ready": bool(st.scalar("SELECT COUNT(*) FROM cloud_snapshots")),
                    "summary": [json.loads(r["row_json"]) for r in st.rows("SELECT row_json FROM cmdb_summary ORDER BY row_no")]}
        if path == "/api/migration":
            return {"groups": [{"grp": g, "total": v[0], "installed": v[1]} for g, v in migration.by_group(migration.detail(st))]}
        if path == "/api/host":
            if not valid_ip(q.get("ip", "")):
                raise UserError("IP 格式不对")
            return linkage.profile(st, q["ip"])
        if path == "/api/data":
            return {"profile": self.profile, "dir": st.dir, "backups": st.list_backups(), "excluded": st.rows("SELECT * FROM excluded_ips ORDER BY ip"),
                    "batches": st.rows("SELECT * FROM import_batches ORDER BY id DESC LIMIT 20"),
                    "empty": not st.scalar("SELECT (SELECT COUNT(*) FROM host_ledger)+(SELECT COUNT(*) FROM cmdb_assets)")}
        return None

    # ---- POST ----
    def post(self, path, b):
        st = self.store
        action = {"/api/ledger/archive": ledger.archive, "/api/ledger/restore": ledger.restore,
                  "/api/ledger/normalize_reasons": ledger.normalize, "/api/cloud/delete": ledger.delete_cloud,
                  "/api/batch_edit": views.batch_edit}.get(path)
        if action:
            return action(st, b)
        if path == "/api/preview":
            try:
                files = [(os.path.basename(str(f["name"])), base64.b64decode(f["data"], validate=True)) for f in b.get("files", [])]
            except (KeyError, TypeError, binascii.Error):
                raise UserError("文件内容不完整，请重新拖入")
            return self.service.preview(b.get("kind"), files, b.get("day"), b.get("cloud_day"))
        if path == "/api/commit":
            return self.service.commit(b.get("token"))
        if path == "/api/edit":
            views.edit(st, b.get("view"), b.get("id"), b.get("field"), b.get("value"))
            return {"ok": True}
        if path == "/api/anomaly":
            with st.tx(bump=True) as con:
                a, u = cloud.add_manual(con, b.get("lines"), check_day(b.get("day") or now()[:10]))
            return {"added": a, "updated": u}
        if path == "/api/exclude":
            ip = (b.get("ip") or "").strip()
            if not valid_ip(ip):
                raise UserError("IP 格式不对")
            with st.tx(bump=True) as con:
                if b.get("remove"):
                    con.execute("DELETE FROM excluded_ips WHERE ip=?", (ip,))
                else:
                    con.execute("INSERT OR REPLACE INTO excluded_ips VALUES(?,?,'手工')", (ip, b.get("note") or None))
            return {"ok": True}
        if path == "/api/backup":
            return {"name": st.backup("手动")}
        if path == "/api/restore":
            self.service.pending = {}
            return {"safety": st.restore(b.get("name"))}
        if path == "/api/profile":
            self.switch(b.get("profile"))
            return {"ok": True}
        if path == "/api/export":
            kind, day = b.get("kind"), now()[:10]
            if kind == "ledger":
                return "主机纳管台账.xlsx", exporter.ledger_book(st)
            if kind == "migration":
                return "迁移进度台账.xlsx", exporter.migration_book(st)
            if kind == "view" and b.get("view") in views.VIEWS:
                v = b["view"]
                name = "亚信信舱催装清单" if v == "migration" else views.VIEWS[v]["title"]
                return "%s-%s.xlsx" % (name, day), exporter.view_book(st, v, b.get("q"), b.get("filters"), b.get("type"))
        return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    app = None

    def log_message(self, *a):
        pass

    def reply(self, code, body, ctype="application/json; charset=utf-8", extra=()):
        self.send_response(code)
        for k, v in (("Content-Type", ctype), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                     ("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")) + tuple(extra):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json(self, code, obj):
        self.reply(code, json.dumps(obj, ensure_ascii=False).encode())

    def allowed(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):  # 防 DNS 重绑定
            self.close_connection = True
            self.json(403, {"error": "拒绝访问"})
            return False
        return True

    def authed(self):
        if hmac.compare_digest((self.headers.get("X-Auth-Token") or "").encode(), self.app.token.encode()):
            return True
        self.close_connection = True
        self.json(401, {"error": "未授权"})
        return False

    def run(self, fn):
        try:
            with self.app.lock:
                r = fn()
            if r is None:
                self.json(404, {"error": "接口不存在"})
            elif isinstance(r, tuple):
                self.reply(200, r[1], XLSX, [("Content-Disposition", "attachment; filename*=UTF-8''" + quote(r[0]))])
            else:
                self.json(200, r)
        except UserError as e:
            self.json(400, {"error": str(e)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            self.json(500, {"error": "处理失败，数据未改动。详情见运行日志"})

    def do_GET(self):
        if not self.allowed():
            return
        u = urlparse(self.path)
        if u.path.startswith("/api/"):
            if self.authed():
                self.run(lambda: self.app.get(u.path, {k: v[0] for k, v in parse_qs(u.query).items()}))
            return
        name = "index.html" if u.path == "/" else u.path[1:]
        p = os.path.join(WEB, name)
        if not re.fullmatch(r"[\w.-]+", name) or not os.path.isfile(p):
            return self.json(404, {"error": "不存在"})
        with open(p, "rb") as f:
            t = mimetypes.guess_type(p)[0] or "application/octet-stream"
            self.reply(200, f.read(), t + ("; charset=utf-8" if t.startswith("text") or "javascript" in t else ""))

    def do_POST(self):
        if not self.allowed() or not self.authed():
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= MAX_BODY:
            self.close_connection = True
            return self.json(413, {"error": "文件过大"})
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self.json(400, {"error": "请求格式不对"})
        self.run(lambda: self.app.post(urlparse(self.path).path, body))


def serve(app, port=0):
    h = type("H", (Handler,), {"app": app})
    s = ThreadingHTTPServer(("127.0.0.1", port), h)
    s.daemon_threads = True
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--profile", choices=("prod", "test"))
    ap.add_argument("--watch-stdin", action="store_true", help="父进程退出时自动结束")
    a = ap.parse_args()
    os.umask(0o077)
    app = App(a.data_dir)
    if a.profile and a.profile != app.profile:
        app.switch(a.profile)
    s = serve(app, a.port)
    print(json.dumps({"url": "http://127.0.0.1:%d/#%s" % (s.server_address[1], app.token)}), flush=True)
    if a.watch_stdin:
        def wait():
            sys.stdin.buffer.read()
            os._exit(0)
        threading.Thread(target=wait, daemon=True).start()
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

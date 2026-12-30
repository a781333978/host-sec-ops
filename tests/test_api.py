import base64
import http.client
import json
import shutil
import tempfile
import threading
import unittest

from server import main
from tests.helpers import hosts


class Api(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.app = main.App(d)
        self.addCleanup(lambda: self.app.store.close())
        self.srv = main.serve(self.app)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, body=None, token=True, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"X-Auth-Token": self.app.token if token is True else token} if token else {}
        if host:
            h["Host"] = host
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def test_auth(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        for token in (None, "wrong"):
            self.assertEqual(self.req("GET", "/api/home", token=token)[0].status, 401)
            self.assertEqual(self.req("POST", "/api/backup", {}, token=token)[0].status, 401)
        self.assertEqual(self.req("GET", "/api/home")[0].status, 200)
        self.assertEqual(self.req("GET", "/api/home", host="evil.example")[0].status, 403)

    def test_static_cannot_escape(self):
        self.assertEqual(self.req("GET", "/", token=None)[0].status, 200)
        for p in ("/../server/main.py", "/..%2fserver%2fmain.py", "/schema.sql"):
            self.assertEqual(self.req("GET", p, token=None)[0].status, 404)

    def test_import_edit_export_and_profile(self):
        n, d = hosts("新", [("10.0.0.1", "2026-01-02 10:00:00")])
        _, b = self.req("POST", "/api/preview", {"kind": "weekly", "files": [{"name": n, "data": base64.b64encode(d).decode()}]})
        p = json.loads(b)
        self.assertEqual(p["day"], "2026-01-02")
        self.assertEqual(self.req("POST", "/api/commit", {"token": p["token"]})[0].status, 200)
        edit = {"view": "ledger", "id": "10.0.0.1", "field": "owner", "value": "某人"}
        self.assertEqual(self.req("POST", "/api/edit", edit)[0].status, 200)
        self.assertEqual(self.req("POST", "/api/edit", dict(edit, field="status"))[0].status, 400)
        self.assertEqual(json.loads(self.req("GET", "/api/host?ip=10.0.0.1")[1])["host"]["owner"], "某人")
        self.assertEqual(self.req("POST", "/api/export", {"kind": "ledger"})[1][:2], b"PK")
        self.req("POST", "/api/profile", {"profile": "test"})
        self.assertEqual(json.loads(self.req("GET", "/api/view?view=ledger")[1])["total"], 0)
        self.req("POST", "/api/profile", {"profile": "prod"})
        self.assertEqual(json.loads(self.req("GET", "/api/view?view=ledger")[1])["total"], 1)

import glob
import io
import os
import shutil
import tempfile
import unittest
import zipfile

from server import db, service, xlsx_io

_LOCAL_SAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample_data")
SAMPLES = os.environ.get("HOSTSEC_SAMPLES") or (_LOCAL_SAMPLES if os.path.isdir(_LOCAL_SAMPLES) else "/work/code/tools/host-sec-dev-kit/sample_data")
HAS_SAMPLES = os.path.isdir(SAMPLES)
NEW_HEAD = ["序号", "主显示IP", "外网IP", "内网IP", "主机名", "工作组", "操作系统", "安装时间", "最后在线时间", "当月是否在线"]
OLD_HEAD = NEW_HEAD[:-1]


def sample(pattern):
    p = glob.glob(os.path.join(SAMPLES, pattern))
    assert p, pattern
    with open(p[0], "rb") as f:
        return os.path.basename(p[0]), f.read()


def book(*sheets):
    return xlsx_io.write_workbook(list(sheets))


def hosts(platform, rows, name=None):
    """rows: [(ip, 最后在线, 工作组)]"""
    head = NEW_HEAD if platform == "新" else OLD_HEAD
    body = [[i, r[0], r[0], r[0] + ";fe80::1", "h%d" % i, r[2] if len(r) > 2 else "甲区", "Linux", "2026-01-01 00:00:00", r[1], "是"][:len(head)]
            for i, r in enumerate(rows, 1)]
    return name or "主机列表%s.xlsx" % ("" if platform == "新" else " (1)"), book(("Sheet1", [head] + body))


def cloud_file(rows, day="20260109"):
    """rows: [(ip, 客户端, 服务器)]"""
    head = ["实例ID", "实例名称", "私网IP", "IP列表", "客户端状态", "服务器状态", "操作系统类型", "所属vpc"]
    return "assetInstance_%s.xlsx" % day, book(("Sheet0", [head] + [["i-" + r[0], "n-" + r[0], r[0], "169.254.1.1," + r[0], r[1], r[2], "Linux", "v"] for r in rows]))


def rezip(data, edit):
    src, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n in src.namelist():
            z.writestr(n, edit(n, src.read(n)))
    return out.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.st = db.Store(self.dir)
        self.addCleanup(self.st.close)
        self.sv = service.Service(self.st)

    def run_import(self, kind, files, **kw):
        p = self.sv.preview(kind, files, **kw)
        self.sv.commit(p["token"])
        return p

    def ledger(self, ip):
        return self.st.one("SELECT * FROM host_ledger WHERE ip=?", (ip,))

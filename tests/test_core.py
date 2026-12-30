import io
import json
import os
import re
import stat
import unittest
import zipfile

from server import exporter, linkage, views, weekly, xlsx_io
from server.common import UserError, ips
from tests.helpers import Base, book, cloud_file, hosts, rezip

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D1, D2, D3 = "2026-01-02", "2026-01-09", "2026-01-16"


def both_readers(data):
    out = [xlsx_io._read_stdlib(data)]
    if xlsx_io.openpyxl:
        out.append(xlsx_io._read_openpyxl(data))
    return out


class Reader(unittest.TestCase):
    def test_empty_fill_is_repaired(self):
        good = book(("表", [["a", "b"], ["1", 2]]))
        bad = rezip(good, lambda n, b: re.sub(rb"<fills.*?</fills>", b'<fills count="2"><fill/><fill></fill></fills>', b, flags=re.S) if n == "xl/styles.xml" else b)
        if xlsx_io.openpyxl:
            with self.assertRaises(TypeError):
                xlsx_io.openpyxl.load_workbook(io.BytesIO(bad))
        for r in both_readers(bad) + [xlsx_io.read_workbook(bad)]:
            self.assertEqual(r, {"表": [["a", "b"], ["1", 2]]})
        styles = zipfile.ZipFile(io.BytesIO(xlsx_io.fix_styles(bad))).read("xl/styles.xml")
        self.assertEqual(styles.count(b"<fill>"), 2)

    def test_both_writers_read_back_the_same(self):
        rows = [["名称", "在线率", "数"], ["=1+1", 0.5, 3], ["a<b>&\n换行", None, 2.25]]
        blobs = [xlsx_io._write_stdlib([("页", rows)], {"在线率"})]
        if xlsx_io.openpyxl:
            blobs.append(xlsx_io._write_openpyxl([("页", rows)], {"在线率"}))
        for b in blobs:
            for r in both_readers(b):
                self.assertEqual(r["页"], rows)

    def test_banner_and_duplicate_heads(self):
        h, b = xlsx_io.table([["横幅，共 3 台"], ["网络区域", "部门", "部门"], ["甲", "x", "y"], ["乙"]])
        self.assertEqual(h, ["网络区域", "部门", "部门_2"])
        self.assertEqual(b[0], {"网络区域": "甲", "部门": "x", "部门_2": "y"})
        self.assertEqual(len(b), 2)

    def test_vertical_merge_fills_down(self):
        self.assertEqual(xlsx_io._finish({1: {1: "h"}, 2: {1: "n", 2: "a"}, 3: {2: "b"}}, [(1, 2, 1, 3)]), [["h"], ["n", "a"], ["n", "b"]])

    def test_zip_gbk_names(self):
        _, data = hosts("新", [("10.0.0.1", D1 + " 10:00:00")])
        names = ["主机列表.xlsx", "告警中心列表.xlsx"]
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:  # 先用等长占位名，再换成 GBK 字节，得到未标 UTF-8 的压缩包
            for i, n in enumerate(names):
                z.writestr(str(i) * len(n.encode("gbk")), data)
        raw = b.getvalue()
        for i, n in enumerate(names):
            raw = raw.replace(str(i).encode() * len(n.encode("gbk")), n.encode("gbk"))
        self.assertEqual([n for n, _ in xlsx_io.zip_members(raw)], names)
        ex = weekly.load_exports([("周五.zip", raw)])
        self.assertEqual(([h["name"] for h in ex["hosts"]], ex["ignored"]), (names[:1], names[1:]))

    def test_ips(self):
        self.assertEqual(ips("VIP10.1.2.1~3\nx 10.9.9.9/30、10.0.0.256"), ["10.1.2.1", "10.9.9.9", "10.1.2.2", "10.1.2.3"])
        self.assertEqual(ips("10.1.1.1/10.2.2.2"), ["10.1.1.1", "10.2.2.2"])
        self.assertEqual(ips("10.7.0.2826 1.2.3.4.5"), [])


class Weekly(Base):
    def week(self, day, rows, plat="旧", **kw):
        return self.run_import("weekly", [hosts(plat, rows)], day=day, **kw)["weekly"]["summary"]

    def first(self):
        self.week(D1, [("10.0.0.1", D1 + " 10:00:00"), ("10.0.0.2", D1 + " 10:00:00"), ("10.0.0.3", "2025-12-01 10:00:00")])

    SECOND = [("10.0.0.1", D1 + " 10:00:00"), ("10.0.0.3", D2 + " 09:00:00"), ("10.0.0.4", D2 + " 09:00:00")]

    def test_changes(self):
        self.first()
        s = self.week(D2, self.SECOND)
        self.assertEqual([s[k] for k in ("total", "online", "offline", "added", "gone", "new_offline", "recovered")], [3, 2, 1, 1, 1, 1, 1])
        self.assertEqual(self.ledger("10.0.0.2")["status"], "下线")
        self.assertEqual(self.ledger("10.0.0.1")["off_streak"], 1)
        t = self.st.one("SELECT * FROM offline_traces WHERE check_date=?", (D2,))
        self.assertEqual((t["kind"], t["days"]), ("新增离线", 7))

    def test_same_day_reimport_is_idempotent_and_keeps_manual(self):
        self.first()
        a = self.week(D2, self.SECOND)
        for f, v in (("offline_reason", "关机"), ("owner", "某人"), ("remark", "备注")):
            views.edit(self.st, "ledger", "10.0.0.1", f, v)
        before = self.st.rows("SELECT * FROM host_ledger ORDER BY ip")
        self.assertEqual(self.week(D2, self.SECOND), a)
        self.assertEqual(self.st.rows("SELECT * FROM host_ledger ORDER BY ip"), before)
        self.week(D3, [("10.0.0.1", D3 + " 08:00:00")])
        r = self.ledger("10.0.0.1")
        self.assertEqual((r["offline_reason"], r["owner"], r["remark"], r["status"]), ("关机", "某人", "备注", "在线"))

    def test_wrong_file_then_corrected(self):
        self.first()
        self.week(D2, [("10.0.0.9", D2 + " 09:00:00")])
        s = self.week(D2, self.SECOND)
        self.assertEqual((s["gone"], s["added"], s["new_offline"], s["recovered"]), (1, 1, 1, 1))
        self.assertIsNone(self.ledger("10.0.0.9"))

    def test_preview_writes_nothing_and_expires(self):
        p = self.sv.preview("weekly", [hosts("新", [("10.0.0.1", D1)])], day=D1)
        self.assertEqual(self.st.scalar("SELECT COUNT(*) FROM host_ledger"), 0)
        self.sv.commit(p["token"])
        with self.assertRaises(UserError):
            self.sv.commit(p["token"])
        self.assertEqual(len(self.st.list_backups()), 1)

    def test_older_week_rejected(self):
        self.week(D2, self.SECOND)
        with self.assertRaises(UserError):
            self.sv.preview("weekly", [hosts("旧", self.SECOND)], day=D1)

    def test_merge_two_platforms_and_exclusion(self):
        with self.st.tx() as c:
            c.execute("INSERT INTO excluded_ips VALUES('10.0.0.5','x','t')")
        self.run_import("weekly", [hosts("新", [("10.0.0.1", D1 + " 10:00:00", None), ("10.0.0.5", D1)]), hosts("旧", [("10.0.0.1", "2025-12-30 10:00:00", "乙区")])], day=D1)
        r = self.ledger("10.0.0.1")
        self.assertEqual((r["platform"], r["status"], r["grp"]), ("新+旧", "在线", "乙区"))
        self.assertIsNone(self.ledger("10.0.0.5"))

    def test_report_has_no_ip(self):
        self.first()
        self.week(D2, self.SECOND)
        t = exporter.weekly_text(self.st)
        self.assertNotRegex(t, r"\d+\.\d+\.\d+\.\d+|[*#`|]")
        with self.st.tx() as c:
            c.execute("UPDATE offline_traces SET grp='10.0.0.0段'")
        with self.assertRaises(UserError):
            exporter.weekly_text(self.st)

    def test_restore(self):
        self.first()
        name = self.st.backup("t")
        self.week(D2, self.SECOND)
        self.st.restore(name)
        self.assertEqual(self.ledger("10.0.0.2")["status"], "在线")
        with self.assertRaises(UserError):
            self.st.restore("../x.db")

    def test_file_permissions(self):
        self.st.backup("t")
        self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
        for p in (self.st.path, os.path.join(self.st.backups, self.st.list_backups()[0]["name"])):
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)


class Migration(Base):
    def setUp(self):
        super().setUp()
        head = ["主显示IP", "主机名", "工作组", "迁移批次", "计划完成", "业务名称", "业务责任人", "安装进度"]
        self.plan = ("排期.xlsx", book(("主机迁移明细", [head, ["10.0.0.1", "a", "甲", "1", "1月", "业务", "张", None], ["10.0.0.2", "b", "甲", "1", "1月", "业务", "李", "密码错误"],
                                                  ["10.0.0.3", "c", "乙", "1", "1月", "业务", "李", "已安装"]])))
        self.run_import("init", [self.plan])

    def row(self, ip):
        return next(r for r in views.load(self.st, "migration") if r["ip"] == ip)

    def test_progress(self):
        m = self.run_import("weekly", [hosts("新", [("10.0.0.1", D1), ("10.0.0.8", D1)])], day=D1)["migration"]
        self.assertEqual((m["total"], m["installed"], m["extra"], m["mismatch"]), (3, 1, 1, 1))
        self.assertEqual(self.row("10.0.0.2")["migration_issue"], "密码错误")
        for f in ("migration_issue", "progress", "planned_date", "notify_status", "owner"):
            views.edit(self.st, "migration", "10.0.0.2", f, "手填" + f)
        m = self.run_import("weekly", [hosts("新", [("10.0.0.1", D2), ("10.0.0.2", D2)])], day=D2)["migration"]
        self.assertEqual(m["new_installed"], 1)
        r = self.row("10.0.0.2")
        self.assertEqual((r["state"], r["change"], r["progress"], r["owner"]), ("已安装", "本次新装", "手填progress", "手填owner"))
        again = self.run_import("weekly", [hosts("新", [("10.0.0.1", D2), ("10.0.0.2", D2)])], day=D2)["migration"]
        self.assertEqual(again, m)
        self.run_import("init", [self.plan])
        self.assertEqual(self.row("10.0.0.2")["planned_date"], "手填planned_date")

    def test_call_list_only_pending(self):
        self.run_import("weekly", [hosts("新", [("10.0.0.1", D1)])], day=D1)
        b = xlsx_io.read_workbook(exporter.view_book(self.st, "migration", "", {"owner": "李"}))
        self.assertEqual([r[0] for r in b["催装清单"][1:]], ["10.0.0.2", "10.0.0.3"])
        self.assertEqual(b["按责任人"][1], ["李", 2])


class Cloud(Base):
    def imp(self, rows, day):
        return self.run_import("weekly", [cloud_file(rows, day.replace("-", ""))])["cloud"]

    def status(self, ip):
        return self.st.one("SELECT * FROM cloud_anomalies WHERE ip=?", (ip,))

    def test_lifecycle(self):
        c = self.imp([("10.1.0.1", "online", "Running"), ("10.1.0.2", "offline", "Running"), ("10.1.0.3", "offline", "notRunning")], D1)
        self.assertEqual([c[k] for k in ("total", "online", "offline", "stopped", "added")], [3, 1, 1, 1, 2])
        views.edit(self.st, "cloud", "10.1.0.2", "progress", "处理中")
        rows = [("10.1.0.2", "online", "Running"), ("10.1.0.3", "offline", "notRunning")]
        for _ in range(2):  # 同日重导结果一致
            c = self.imp(rows, D2)
            self.assertEqual((c["added"], c["updated"], c["recovered"]), (0, 1, 1))
        r = self.status("10.1.0.2")
        self.assertEqual((r["status"], r["progress"], r["last_seen"]), ("已恢复待确认", "处理中", D1))
        self.assertEqual((self.status("10.1.0.3")["last_seen"], self.status("10.1.0.3")["kind"]), (D2, "关机"))
        self.imp([("10.1.0.2", "offline", "Running")], D3)
        self.assertEqual(self.status("10.1.0.2")["status"], "持续异常")
        self.assertEqual(self.status("10.1.0.3")["observed"], "本期导出未见")
        with self.assertRaises(UserError):
            self.imp(rows, D2)

    def test_mixed_drop_and_report(self):
        p = self.run_import("weekly", [hosts("旧", [("10.0.0.1", D2)]), cloud_file([("10.1.0.2", "offline", "Running")])])
        self.assertEqual((p["day"], p["cloud_day"]), (D2, D2))
        t = exporter.weekly_text(self.st)
        self.assertIn("总实例 1 台，在线 0 台，离线 1 台，关机 0 台", t)
        self.assertNotRegex(t, r"\d+\.\d+\.\d+\.\d+")

    def test_manual_lines(self):
        from server import cloud
        with self.st.tx() as c:
            self.assertEqual(cloud.add_manual(c, "10.1.0.9\tn\tLinux\t云上未受保护\n10.1.0.8", D1), (2, 0))
        self.imp([("10.1.0.9", "offline", "Running")], D2)
        self.assertEqual(self.status("10.1.0.9")["kind"], "云上未受保护")


CLOUD_HEAD = ["虚拟机名称", "业务区域", "IP", "业务名称", "应用负责人", "资产在线情况", "扩展列"]
LOCAL_HEAD = ["设备名称", "业务区域", "设备类型", "业务名称", "（应用）负责人", "部门名称", "开发负责人", "部门名称", "业务地址", "管理口地址", "主机安全纳管"]


def cmdb_book(cloud_rows, local_rows=None):
    s = [("云上服务器", [CLOUD_HEAD] + cloud_rows)]
    if local_rows is not None:
        s.append(("云下服务器", [LOCAL_HEAD] + local_rows))
    return "全量资产汇总.xlsx", book(*s)


class Cmdb(Base):
    C = [["v1", "甲", "10.1.0.1", "b1", "张", "在线", "x"], ["v2", "甲", "10.1.0.2", "b2", "李", "在线", None],
         ["v3", "甲", "10.1.0.3", "b3", "李", "在线", None], ["v4", "甲", "10.1.0.4", "b4", "李", "/", None], ["v5", "甲", "10.1.0.5", "b5", "李", "已下线", None]]
    L = [["s1", "乙", "物理机", "c1", "王", "d1", "赵", "d2", "10.0.0.1/10.0.0.11", "10.9.0.1", "在线"],
         ["s2", "乙", "虚拟机", "c2", "王", "d1", None, None, "10.0.0.2", "/", "主机安全未纳管"],
         ["s3", "乙", "磁带库", "c3", "王", "d1", None, None, "10.0.0.3", "/", "主机安全未纳管"],
         ["s4", "乙", "物理机", "c4", "王", "d1", None, None, "10.0.0.4", "/", "设备下线"]]

    def test_upsert_diff_and_log(self):
        self.run_import("cmdb", [cmdb_book(self.C, self.L)])
        p = self.sv.preview("cmdb", [cmdb_book(self.C, self.L)])["cmdb"]
        self.assertEqual((p["added"], p["changed"], p["missing"]), (0, 0, 0))
        a = self.st.one("SELECT * FROM cmdb_assets WHERE name='v2'")
        views.edit(self.st, "asset", a["id"], "remark", "手填")
        new = [self.C[0], ["v2", "甲", "10.1.0.2", "b2", "新人", "在线", "补"], ["v9", "甲", "10.1.0.9", "b9", "李", "在线", None], self.C[3], self.C[4]]
        p = self.run_import("cmdb", [("只更新云上.xlsx", cmdb_book(new)[1])])["cmdb"]
        self.assertEqual((p["added"], p["changed"], p["missing"]), (1, 1, 1))
        b = self.st.one("SELECT * FROM cmdb_assets WHERE id=?", (a["id"],))
        self.assertEqual((b["remark"], b["app_owner"], json.loads(b["raw_json"])["扩展列"]), ("手填", "新人", "补"))
        log = {(r["action"], r["field"], r["new_value"]) for r in self.st.rows("SELECT * FROM cmdb_change_log")}
        self.assertEqual(log, {("新增", None, None), ("变更", "应用负责人", "新人"), ("变更", "扩展列", "补"), ("待确认下线", "状态", "待确认下线")})
        self.assertEqual(self.st.scalar("SELECT COUNT(*) FROM cmdb_assets WHERE asset_type='云下服务器'"), 4)
        self.run_import("cmdb", [cmdb_book(self.C)])
        self.assertEqual(self.st.one("SELECT * FROM cmdb_assets WHERE name='v3'")["asset_status"], "在线")

    def test_rename_and_ip_change_do_not_duplicate(self):
        self.run_import("cmdb", [cmdb_book(self.C)])
        new = [["改名", "甲", "10.1.0.1", "b1", "张", "在线", "x"], ["v2", "甲", "10.1.0.22", "b2", "李", "在线", None]] + self.C[2:]
        p = self.run_import("cmdb", [cmdb_book(new)])["cmdb"]
        self.assertEqual((p["added"], p["changed"], p["missing"]), (0, 2, 0))
        self.assertEqual(self.st.scalar("SELECT COUNT(*) FROM cmdb_asset_ips WHERE ip='10.1.0.2'"), 0)

    def test_unnamed_sheet_recognised_by_heads(self):
        self.run_import("cmdb", [cmdb_book(self.C, self.L)])
        p = self.sv.preview("cmdb", [("导出.xlsx", book(("Sheet1", [CLOUD_HEAD] + self.C)))])["cmdb"]
        self.assertEqual(p["types"][0]["type"], "云上服务器")

    def test_linkage(self):
        self.run_import("cmdb", [cmdb_book(self.C, self.L)])
        self.assertEqual(linkage.blind_cloud(self.st), [])
        self.run_import("weekly", [hosts("旧", [("10.0.0.11", D2), ("10.0.0.77", D2)]),
                                   cloud_file([("10.1.0.1", "online", "Running"), ("10.1.0.2", "offline", "Running"), ("10.1.0.5", "online", "Running"), ("10.1.0.66", "online", "Running")])])
        self.assertEqual([r["name"] for r in linkage.blind_onprem(self.st)], ["s2"])
        self.assertEqual({r["name"]: r["finding"] for r in linkage.blind_cloud(self.st)}, {"v2": "安骑士离线", "v3": "安骑士未见"})
        self.assertEqual({r["ip"] for r in linkage.shadow(self.st)}, {"10.0.0.77", "10.1.0.66"})
        self.assertEqual([r["name"] for r in linkage.mismatch(self.st)], ["v5"])
        p = linkage.profile(self.st, "10.0.0.11")
        self.assertEqual((p["assets"][0]["name"], p["host"]["status"], p["assets"][0]["raw"]["部门名称_2"]), ("s1", "在线", "d2"))

    def test_shared_container_ip_is_not_a_match(self):
        with self.st.tx() as c:
            for ip in ("10.0.0.7", "10.0.0.8"):
                c.execute("INSERT INTO host_ledger(ip,status) VALUES(?,'在线')", (ip,))
                c.execute("INSERT INTO host_ips VALUES(?,'172.17.0.1')", (ip,))
        self.assertNotIn("172.17.0.1", linkage.host_index(self.st))

    def test_export_can_be_imported_back(self):
        self.run_import("cmdb", [cmdb_book(self.C, self.L)])
        p = self.sv.preview("cmdb", [("x.xlsx", exporter.view_book(self.st, "cmdb", "", {}))])["cmdb"]
        self.assertEqual((p["added"], p["changed"], p["missing"]), (0, 0, 0))


class Hygiene(unittest.TestCase):
    def test_no_desensitised_codes_in_code(self):
        for d in ("server", "web", "app"):
            for f in os.listdir(os.path.join(ROOT, d)):
                p = os.path.join(ROOT, d, f)
                if os.path.isfile(p):
                    with open(p, encoding="utf-8") as fh:
                        self.assertNotRegex(fh.read(), r"\b(HOST|SYS|USER|SITE|CLOUD|ORG)_\d{2,}", p)

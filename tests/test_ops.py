import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

from server import db, exporter, ledger, views, xlsx_io
from server.common import UserError
from tests.helpers import Base, cloud_file, hosts

A, B, C = "10.0.0.1", "10.0.0.2", "10.0.0.3"
DAY = "2026-01-02"


class Operations(Base):
    def setUp(self):
        super().setUp()
        self.run_import("weekly", [hosts("旧", [(A, "2025-12-01"), (B, ""), (C, DAY)])], day=DAY)

    def test_archive_restore_atomic(self):
        with self.st.tx() as con:
            con.execute("INSERT INTO host_ips VALUES(?,?)", (A, "10.1.1.1"))
            con.execute("UPDATE host_ledger SET offline_category='关机',owner='甲'")
            con.execute("UPDATE host_ledger SET offline_reason='检修' WHERE ip=?", (A,))
        before = self.ledger(A)
        rev = int(self.st.meta("revision"))
        with self.assertRaises(UserError):
            ledger.archive(self.st, dict(ips=[A, "missing"]))
        self.assertEqual(self.ledger(A), before)
        self.assertFalse(self.st.rows("SELECT * FROM excluded_ips"))
        ledger.archive(self.st, dict(ips=[A, A, B]))
        self.assertEqual(int(self.st.meta("revision")), rev + 1)
        self.assertEqual([r["reason"] for r in ledger.archived(self.st)], ["检修", "关机"])
        self.assertTrue(all(r["excluded"] for r in ledger.archived(self.st)))
        self.assertFalse(self.st.rows("SELECT * FROM host_ips WHERE ip=?", (A,)))
        with self.assertRaises(UserError):
            ledger.restore(self.st, dict(ips=[A, C]))
        self.assertIsNone(self.ledger(A))
        self.assertEqual(self.st.scalar("SELECT COUNT(*) FROM excluded_ips"), 2)
        ledger.restore(self.st, dict(ips=[A, B]))
        self.assertEqual(int(self.st.meta("revision")), rev + 2)
        self.assertEqual(self.ledger(A), before)
        self.assertEqual(self.st.scalar("SELECT COUNT(*) FROM host_ips WHERE ip=?", (A,)), 2)
        self.assertFalse(ledger.archived(self.st))
        self.assertFalse(self.st.rows("SELECT * FROM excluded_ips"))

    def test_flags_and_conflict(self):
        ledger.archive(self.st, dict(ip=A, add_exclude=False, reason="退役"))
        self.assertFalse(ledger.archived(self.st)[0]["excluded"])
        self.st.con.execute("INSERT INTO host_ledger(ip) VALUES(?)", (A,))
        with self.assertRaises(UserError):
            ledger.restore(self.st, dict(ip=A))
        self.assertEqual(ledger.archived(self.st)[0]["reason"], "退役")
        ledger.archive(self.st, dict(ip=B))
        ledger.restore(self.st, dict(ip=B, remove_exclude=False))
        self.assertEqual(self.st.scalar("SELECT ip FROM excluded_ips"), B)
        for bad in ([], None, "all", [None]):
            with self.assertRaises(UserError):
                ledger.archive(self.st, dict(ips=bad))

    def test_normalization(self):
        old = "工单记录\n漏扫机已经正常关机，待核"
        self.st.con.execute("UPDATE host_ledger SET offline_reason=?,remark='已有备注' WHERE ip=?", (old, A))
        self.st.con.execute("UPDATE host_ledger SET offline_reason='网络问题',remark='网络问题' WHERE ip=?", (B,))
        backups = self.st.list_backups()
        preview = ledger.normalize(self.st, {})
        self.assertEqual(preview["summary"]["关机"], 1)
        self.assertEqual(self.ledger(A)["offline_reason"], old)
        self.assertEqual(self.st.list_backups(), backups)
        with patch.object(self.st, "backup", side_effect=OSError):
            with self.assertRaises(OSError):
                ledger.normalize(self.st, dict(dry_run=False))
        self.assertIsNone(self.ledger(A)["offline_category"])
        result = ledger.normalize(self.st, dict(dry_run=False))
        self.assertIn("整理离线原因前", result["backup"])
        self.assertEqual(self.ledger(A)["remark"], "已有备注\n" + old)
        self.assertEqual(self.ledger(B)["remark"], "网络问题")
        self.assertEqual(ledger.normalize(self.st, dict(dry_run=False))["count"], 0)
        self.assertEqual(len(self.st.list_backups()), len(backups) + 1)
        self.assertIn("含漏扫机正常关机 1 台", exporter.weekly_text(self.st))
        self.st.restore(result["backup"])
        self.assertEqual(self.ledger(A)["offline_reason"], old)

    def test_keywords(self):
        for idx, examples in enumerate([["防火墙", "cmdb待核"], ["业务自行安装", "自己安装", "未装"],
                                        ["漏扫关机", "关机"], ["磁盘", "网络", "未上线", "rdp", "Agent", "脚本"],
                                        ["确认", "待核"], ["更换ip", "已下线", "待下线关机"], ["不明"]]):
            for example in examples:
                self.assertEqual(ledger.classify(example)[0], ledger.CATEGORIES[idx])

    def test_batch_validation_and_filters(self):
        body = dict(view="ledger", ids=[A, B], changes={"owner": "甲", "offline_category": "例行维护"})
        for invalid in [dict(changes={"owner": "乙", "ip": A}), dict(ids=[B, "missing"]), dict(view="asset")]:
            with self.assertRaises(UserError):
                views.batch_edit(self.st, dict(body, **invalid))
            self.assertIsNone(self.ledger(B)["owner"])
        views.batch_edit(self.st, body)
        views.edit(self.st, "ledger", A, "offline_category", "")
        rows, _ = views.query(self.st, "ledger", filters={"status": "离线", "offline_category": "未分类"})
        self.assertEqual([r["ip"] for r in rows], [A])
        self.assertEqual(self.ledger(B)["offline_category"], "例行维护")
        self.st.con.execute("INSERT INTO migration_schedule(ip) VALUES(?)", (A,))
        views.batch_edit(self.st, dict(view="migration", ids=[A], changes={"owner": "乙", "progress": "复核"}))
        self.assertEqual(views.load(self.st, "migration")[0]["owner"], "乙")

    def test_category_and_archive_roundtrip(self):
        views.edit(self.st, "ledger", A, "offline_category", "维护")
        ledger.archive(self.st, dict(ip=B))
        blob = exporter.ledger_book(self.st)
        self.assertEqual(len(xlsx_io.read_workbook(blob)["台账"][0]), 12)
        self.st.con.execute("DELETE FROM host_ledger")
        self.st.con.execute("DELETE FROM archived_offline_hosts")
        self.run_import("init", [("台账.xlsx", blob)])
        self.assertEqual(self.ledger(A)["offline_category"], "维护")
        ledger.restore(self.st, dict(ip=B))
        self.assertEqual(self.ledger(B)["status"], "离线")

    def test_snapshot_period_and_ip(self):
        self.st.con.execute("UPDATE weekly_snapshots SET total=719, online=649, offline=70")
        d = self.sv.home()
        self.assertEqual(d["period"], "2025.12.29-01.02")
        self.assertEqual(d["table_rows"][0][:6], [d["period"], "安全狗", 719, 649, 70, "90%"])
        self.assertEqual(d["unclassified_offline"], 2)
        self.assertTrue(d["report_warnings"])
        self.assertEqual(len(d["table_text"].split("\t")), 7)
        self.assertIn("未分类 2 台", d["text"])
        for value in [A, "2001:db8::1", "标题\t附加列", "标题\n附加行"]:
            with self.assertRaises(UserError):
                exporter.weekly_table(self.st, period=value)
        views.edit(self.st, "ledger", A, "offline_category", "排查" + A)
        for fn in [exporter.weekly_table, exporter.weekly_text]:
            with self.assertRaises(UserError):
                fn(self.st)

    def test_cloud_summary_and_delete(self):
        self.run_import("weekly", [cloud_file([(A, "offline", "Running"), (B, "offline", "Stopped")])])
        self.st.con.execute("UPDATE cloud_anomalies SET kind='云上未受保护' WHERE ip=?", (A,))
        views.batch_edit(self.st, dict(view="cloud", ids=[A, B], changes={"reason": "复核"}))
        self.assertEqual(ledger.reasons(self.st)["reasons"], ["复核"])
        row = self.sv.home()["table_rows"][1]
        self.assertEqual(row[:6], ["", "安骑士", 2, 0, 2, "0%"])
        self.assertIn("未受保护 1 台", row[-1])
        self.st.con.execute("UPDATE cloud_anomalies SET kind=?", (C,))
        with self.assertRaises(UserError):
            exporter.weekly_text(self.st)
        ledger.delete_cloud(self.st, dict(ips=[A, B]))
        self.assertIn("离线 1 台、关机 1 台", self.sv.home()["table_text"])
        self.run_import("weekly", [cloud_file([(A, "online", "Running")], "20260110")])
        self.assertIn("全部在线，无异常", self.sv.home()["table_text"])

    def test_old_db(self):
        with tempfile.TemporaryDirectory() as path:
            con = sqlite3.connect(Path(path) / db.DB_NAME)
            con.execute("CREATE TABLE host_ledger(ip TEXT PRIMARY KEY, offline_reason TEXT)")
            con.execute("INSERT INTO host_ledger VALUES(?, '原文')", (A,))
            con.commit()
            con.close()
            for _ in range(2):
                st = db.Store(path)
                try:
                    self.assertEqual(st.one("SELECT * FROM host_ledger"), dict(ip=A, offline_reason="原文", offline_category=None))
                finally:
                    st.close()

    def test_preview_revision_and_empty_snapshot(self):
        views.edit(self.st, "ledger", A, "offline_reason", "关机")
        preview = ledger.normalize(self.st, {})
        views.edit(self.st, "ledger", A, "offline_reason", "网络")
        with self.assertRaises(UserError):
            ledger.normalize(self.st, dict(dry_run=False, revision=preview["revision"]))
        self.st.con.execute("INSERT INTO weekly_snapshots(check_date,total,online,offline) VALUES('2026-04-01',0,0,0)")
        report = self.sv.home()
        self.assertEqual(report["period"], "2026.03.30-04.01")
        self.assertEqual(report["table_rows"][0][5], "0%")
        self.assertIn("历史周报", self.sv.home(DAY)["report_warnings"][0])

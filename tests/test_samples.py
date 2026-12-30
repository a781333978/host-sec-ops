"""用脱敏样例做整体验收；期望值由 reference_scripts 的口径独立算出。"""
import unittest

from server import exporter, linkage, views, xlsx_io
from tests.helpers import HAS_SAMPLES, Base, sample

INIT = ("主机纳管台账*", "迁移进度台账*", "主机安全平台迁移排期表*", "全量资产汇总*", "蜜罐*")
WEEK = ("原始表/*/主机列表_新*", "原始表/*/主机列表_旧*")
CLOUD = "云上安骑士/*.zip"


@unittest.skipUnless(HAS_SAMPLES, "没有样例数据")
class Samples(Base):
    def test_readers_agree(self):
        if not xlsx_io.openpyxl:
            self.skipTest("没有 openpyxl")
        for p in INIT[:4] + WEEK + ("云上安骑士/*.xlsx",):
            d = sample(p)[1]
            self.assertEqual(xlsx_io._read_stdlib(d), xlsx_io._read_openpyxl(d), p)

    def test_full_cycle(self):
        n = lambda sql: self.st.scalar(sql)
        self.run_import("init", [sample(p) for p in INIT])
        self.assertEqual([n("SELECT COUNT(*) FROM " + t) for t in ("host_ledger", "weekly_snapshots", "cloud_anomalies", "cmdb_assets", "cmdb_change_log")], [721, 8, 5, 2861, 0])
        self.assertEqual(n("SELECT COUNT(DISTINCT check_date) FROM offline_traces"), 8)
        manual = "SELECT ip,offline_reason,owner,remark FROM host_ledger ORDER BY ip"
        mig = "SELECT ip,migration_issue,progress,planned_date,notify_status FROM migration_progress ORDER BY ip"
        before = self.st.rows(manual), self.st.rows(mig)
        self.assertEqual(sum(bool(r["offline_reason"]) for r in before[0]), 75)

        for _ in range(2):
            p = self.run_import("weekly", [sample(x) for x in WEEK])
            s, m = p["weekly"]["summary"], p["migration"]
            self.assertEqual([s[k] for k in ("total", "online", "offline", "added", "gone", "new_offline", "recovered")], [719, 649, 70, 0, 0, 2, 7])
            self.assertEqual([m[k] for k in ("total", "installed", "pending", "extra", "mismatch")], [659, 492, 167, 53, 0])
        self.assertEqual((self.st.rows(manual), self.st.rows(mig)), before)
        self.assertEqual(n("SELECT COUNT(*) FROM offline_traces WHERE check_date='2026-12-04'"), 70)

        c = self.run_import("weekly", [sample(CLOUD)])["cloud"]
        self.assertEqual([c[k] for k in ("total", "online", "offline", "stopped", "added", "updated", "recovered")], [283, 275, 6, 2, 5, 3, 1])

        count = {v: len(views.load(self.st, v)) for v in ("blind", "blind_cloud", "shadow", "mismatch")}
        self.assertEqual((count["blind"], count["blind_cloud"], count["shadow"]), (313, 5, 117))
        a = linkage.blind_cloud(self.st)[0]
        self.assertTrue(linkage.profile(self.st, a["ip"])["assets"])

        t = exporter.weekly_text(self.st)
        self.assertNotRegex(t, r"\d+\.\d+\.\d+\.\d+")
        self.assertIn("总实例 283 台", t)

        b = xlsx_io.read_workbook(exporter.ledger_book(self.st))
        self.assertEqual((len(b["台账"]), len(b["周汇总"]), len(b["离线留痕-1204"])), (722, 10, 71))
        src = xlsx_io.read_workbook(sample(INIT[0])[1])
        self.assertEqual(b["台账"][0], src["台账"][0])
        b = xlsx_io.read_workbook(exporter.migration_book(self.st))
        src = xlsx_io.read_workbook(sample(INIT[1])[1])
        self.assertEqual(b["明细"][0], src["明细"][0])
        self.assertEqual((len(b["明细"]), len(b["迁移表外新装"]), len(b["已下线删除归档"])), (660, 54, len(src["已下线删除归档"])))

    def test_exported_ledgers_reinitialise_an_empty_db(self):
        self.run_import("init", [sample(p) for p in INIT])
        self.run_import("weekly", [sample(x) for x in WEEK])
        a, b = exporter.ledger_book(self.st), exporter.migration_book(self.st)
        cols = "SELECT ip,grp,status,off_streak,off_total,offline_reason,owner,remark,platform FROM host_ledger ORDER BY ip"
        old = self.st.rows(cols)
        with self.st.tx(bump=True) as c:
            for t in ("host_ledger", "weekly_snapshots", "offline_traces", "migration_progress", "cloud_anomalies"):
                c.execute("DELETE FROM " + t)
        self.run_import("init", [("a.xlsx", a), ("b.xlsx", b)])
        self.assertEqual(self.st.rows(cols), old)

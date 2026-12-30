"""预览 → 确认 的统一流程，以及首页数据。"""
import hashlib
import secrets

from . import cloud, cmdb, exporter, initial, migration, weekly
from .common import UserError, check_day, now


class Service:
    def __init__(self, store):
        self.store = store
        self.pending = {}

    def _keep(self, kind, payload, files):
        h = hashlib.sha256()
        for d in sorted(hashlib.sha256(b).hexdigest() for _, b in files):
            h.update(d.encode())
        token = secrets.token_urlsafe(12)
        self.pending = {token: dict(kind=kind, payload=payload, hash=h.hexdigest(), files=" + ".join(n for n, _ in files),
                                    revision=self.store.meta("revision"))}
        dup = self.store.one("SELECT created_at,check_date FROM import_batches WHERE file_hash=? ORDER BY id DESC LIMIT 1", (h.hexdigest(),))
        return {"token": token, "kind": kind, "duplicate": dup}

    def preview(self, kind, files, day=None, cloud_day=None):
        if not files:
            raise UserError("没有收到文件")
        with self.store.lock:
            if kind == "weekly":
                return self._weekly(files, day, cloud_day)
            if kind == "cmdb":
                loaded = cmdb.load(self.store, files)
                return dict(self._keep(kind, loaded, files), cmdb=cmdb.preview(cmdb.compute(self.store, loaded)))
            if kind == "init":
                loaded = initial.load(self.store, files)
                return dict(self._keep(kind, loaded, files), items=initial.preview(self.store, loaded))
        raise UserError("未知的导入类型")

    def _weekly(self, files, day, cloud_day):
        ex = weekly.load_exports(files)
        if ex["hosts"]:
            day = check_day(day or weekly.guess_day(ex["hosts"]))
        else:
            day = None
        if ex["cloud"]:
            cloud_day = check_day(cloud_day or cloud.day_from_name(ex["cloud"][0]["name"]) or
                                  next((cloud.day_from_name(n) for n, _ in files if cloud.day_from_name(n)), "") or day or now()[:10])
        payload = {"ex": ex, "day": day, "cloud_day": cloud_day if ex["cloud"] else None}
        w, m, c = self._weekly_plan(payload)
        out = self._keep("weekly", payload, files)
        out.update(day=day, cloud_day=payload["cloud_day"], ignored=ex["ignored"])
        if w:
            out["weekly"] = {k: w[k] for k in ("summary", "previous", "overwrite", "warnings")}
            out["migration"] = m and (m.get("summary") or m)
        if c:
            out["cloud"] = dict(c["summary"], updated=c["updated_count"], overwrite=c["overwrite"])
        return out

    def _weekly_plan(self, p):
        w = weekly.compute(self.store, p["ex"]["hosts"], p["day"]) if p["ex"]["hosts"] else None
        m = migration.compute(self.store, p["ex"]["hosts"], p["day"]) if w else None
        c = None
        if p["ex"]["cloud"]:
            f = p["ex"]["cloud"][0]
            c = cloud.compute(self.store, cloud.parse(f["rows"]), p["cloud_day"], f["name"])
        return w, m, c

    def commit(self, token):
        st = self.store
        with st.lock:
            p = self.pending.get(token)
            if not p or p["revision"] != st.meta("revision"):
                raise UserError("预览已过期，请重新导入文件")
            backup = st.backup({"weekly": "周检前", "cmdb": "CMDB更新前", "init": "初始化前"}[p["kind"]])
            with st.tx(bump=True) as con:
                bid = con.execute("INSERT INTO import_batches(kind,files,file_hash,backup,created_at) VALUES(?,?,?,?,?)",
                                  (p["kind"], p["files"], p["hash"], backup, now())).lastrowid
                n, day = (0, 0, 0), None
                if p["kind"] == "weekly":
                    w, m, c = self._weekly_plan(p["payload"])
                    day = p["payload"]["day"] or p["payload"]["cloud_day"]
                    if w:
                        weekly.apply(con, w)
                        migration.apply(con, m)
                        s = w["summary"]
                        n = (s["added"], s["total"] - s["added"], s["gone"])
                    if c:
                        cloud.apply(con, c)
                elif p["kind"] == "cmdb":
                    plan = cmdb.compute(st, p["payload"])
                    v = cmdb.preview(plan, 0)
                    n = (v["added"], v["changed"], v["missing"])
                    cmdb.apply(con, plan, bid, initial=not st.scalar("SELECT COUNT(*) FROM cmdb_assets"))
                else:
                    initial.apply(con, st, p["payload"], bid)
                con.execute("UPDATE import_batches SET check_date=?,added=?,updated=?,removed=? WHERE id=?", (day,) + n + (bid,))
            self.pending = {}
            return {"ok": True, "backup": backup, "batch": bid}

    def home(self, day=None, period=None):
        st = self.store
        weeks = st.rows("SELECT * FROM weekly_snapshots ORDER BY check_date")
        day = day or (weeks[-1]["check_date"] if weeks else None)
        cur = next((w for w in weeks if w["check_date"] == day), None)
        prev = next((w for w in reversed(weeks) if w["check_date"] < (day or "")), None)
        off = weekly.new_offline_list(st, day) if day else []
        owners = {}
        for r in st.rows("SELECT i.ip,a.app_owner,a.business_name FROM cmdb_asset_ips i JOIN cmdb_assets a ON a.id=i.asset_id WHERE i.role='业务' ORDER BY a.asset_status='下线' DESC"):
            owners[r["ip"]] = r
        for r in off:
            o = owners.get(r["ip"]) or {}
            r["cmdb_owner"], r["business"] = o.get("app_owner"), o.get("business_name")
        report = exporter.weekly_table(st, day, period)
        return {**report, "day": day, "current": cur, "previous": prev, "weeks": weeks,
                "migration": st.one("SELECT check_date,total,installed,pending,rate FROM migration_history ORDER BY check_date DESC LIMIT 1"),
                "cloud": exporter.cloud_for(st, day) if day else st.one("SELECT * FROM cloud_snapshots ORDER BY check_date DESC LIMIT 1"),
                "cloud_open": st.scalar("SELECT COUNT(*) FROM cloud_anomalies WHERE status=?", (cloud.OPEN,)),
                "new_offline": off, "text": exporter.weekly_text(st, day, report)}

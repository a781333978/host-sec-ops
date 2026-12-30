"""列表视图：列定义、筛选、行内编辑白名单。页面表格与「导出当前筛选」共用。"""
import json

from . import cloud, cmdb, ledger, linkage, migration
from .common import UserError, ip_sort, iso_day, text

C = lambda k, label, **kw: dict(k=k, label=label, **kw)
E = lambda k, label, **kw: dict(k=k, label=label, edit=True, **kw)
ASSET = [C("ip", "IP"), C("name", "名称"), C("finding", "结论"), C("business_name", "业务名称"), C("app_owner", "责任人"), C("dept", "部门"),
         C("zone", "区域"), C("asset_type", "资产类")]

VIEWS = {
    "archived": dict(title="已归档下线", filters=[], cols=[
        C("ip", "IP"), C("archived_date", "归档日期"), C("grp", "工作组"), C("status", "原状态"),
        C("reason", "归档原因"), C("excluded", "仍在排除名单")]),
    "ledger": dict(title="离线与纳管台账", filters=[("status", "状态"), ("grp", "区域"), ("platform", "平台"), ("offline_category", "离线分类")], cols=[
        C("ip", "IP"), C("hostname", "主机名"), C("grp", "工作组"), C("status", "状态"), C("platform", "平台"), C("last_online", "最后在线"),
        C("off_streak", "连续离线周数"), E("offline_category", "离线分类"), E("offline_reason", "离线说明"), E("owner", "负责人"), E("remark", "备注")]),
    "migration": dict(title="信舱迁移进度", filters=[("state", "状态"), ("grp", "区域"), ("owner", "责任人")], cols=[
        C("ip", "IP"), C("hostname", "主机名"), C("grp", "工作组"), C("state", "状态"), E("business", "业务名称"), E("owner", "责任人"),
        C("plan_done", "计划完成"), E("migration_issue", "迁移问题"), E("progress", "处理进展"), E("planned_date", "计划安装日期"), E("notify_status", "通知状态")]),
    "cloud": dict(title="云上异常跟踪", filters=[("status", "状态"), ("kind", "类型")], cols=[
        C("ip", "IP"), C("hostname", "主机名"), C("kind", "类型"), E("status", "状态", options=[cloud.OPEN, cloud.WAIT, cloud.CLOSED]),
        C("first_seen", "首次登记"), C("last_seen", "最近确认"), E("reason", "原因"), E("owner", "负责人"), E("progress", "处理进展"), E("remark", "备注")]),
    "traces": dict(title="历史离线留痕", filters=[("check_date", "检查日期"), ("kind", "类型"), ("grp", "区域")], cols=[
        C("check_date", "检查日期"), C("ip", "IP"), C("grp", "工作组"), C("last_online", "最后在线"), C("days", "离线天数"), C("kind", "类型"), C("reason", "当时离线原因")]),
    "cmdb": dict(title="CMDB 资产", filters=[("asset_status", "状态"), ("zone", "区域")], cols=[
        C("ip", "IP"), C("name", "名称"), C("business_name", "业务名称"), C("app_owner", "责任人"), C("dept", "部门"), C("zone", "区域"),
        C("os_version", "系统"), C("asset_status", "状态")]),
    "blind": dict(title="云下盲区", filters=[("asset_type", "资产类"), ("zone", "区域"), ("app_owner", "责任人")], cols=ASSET),
    "blind_cloud": dict(title="云上盲区", filters=[("finding", "结论"), ("zone", "区域"), ("app_owner", "责任人")], cols=ASSET),
    "shadow": dict(title="未入库主机", filters=[("source", "来源"), ("state", "状态"), ("grp", "区域")], cols=[
        C("ip", "IP"), C("name", "主机名"), C("source", "来源"), C("grp", "工作组 / VPC"), C("os", "系统"), C("state", "状态"), C("last_online", "最后在线")]),
    "mismatch": dict(title="状态矛盾", filters=[("finding", "结论"), ("asset_type", "资产类")], cols=ASSET),
    "changes": dict(title="变更日志", filters=[("action", "动作"), ("asset_type", "资产类")], cols=[
        C("created_at", "时间"), C("asset_type", "资产类"), C("name", "名称"), C("ip", "IP"), C("action", "动作"), C("field", "字段"),
        C("old_value", "原值"), C("new_value", "新值")]),
}


def load(store, view):
    if view == "archived":
        return ledger.archived(store)
    if view == "ledger":
        rows = store.rows("SELECT ip AS id,* FROM host_ledger")
        rank = {"离线": 0, "在线": 1, "下线": 2}
        return sorted(rows, key=lambda r: (rank.get(r["status"], 3), ip_sort(r["ip"])))
    if view == "migration":
        return sorted(migration.detail(store), key=lambda r: r["state"] == "已安装")
    if view == "cloud":
        rank = {cloud.OPEN: 0, cloud.WAIT: 1}
        return sorted(store.rows("SELECT ip AS id,* FROM cloud_anomalies"), key=lambda r: (rank.get(r["status"], 2), ip_sort(r["ip"])))
    if view == "traces":
        return store.rows("SELECT check_date||ip AS id,* FROM offline_traces ORDER BY check_date DESC,grp,ip")
    if view == "cmdb":
        return store.rows("SELECT *,primary_ip AS ip FROM cmdb_assets ORDER BY id")
    if view == "changes":
        return store.rows("SELECT * FROM cmdb_change_log ORDER BY id DESC LIMIT 20000")
    fn = {"blind": linkage.blind_onprem, "blind_cloud": linkage.blind_cloud, "shadow": linkage.shadow, "mismatch": linkage.mismatch}.get(view)
    if not fn:
        raise UserError("没有这个列表")
    return fn(store)


def query(store, view, q="", filters=None, asset_type=None):
    rows = load(store, view)
    if asset_type:
        rows = [r for r in rows if r["asset_type"] == asset_type]
    filters = {k: v for k, v in (filters or {}).items() if v}
    q = text(q).lower()
    if q:
        skip = ("id", "raw_json")
        rows = [r for r in rows if any(q in text(v).lower() for k, v in r.items() if k not in skip) or q in text(r.get("raw_json")).lower()]
    def facet(r, key):
        return text(r.get(key)) or ("未分类" if key == "offline_category" else "")

    opts = []
    for k, label in VIEWS[view]["filters"]:
        count = {}
        for r in rows:
            if all(facet(r, f) == v for f, v in filters.items() if f != k):
                v = facet(r, k)
                if v:
                    count[v] = count.get(v, 0) + 1
        opts.append({"k": k, "label": label, "options": sorted(count.items(), key=lambda x: x[0], reverse=k == "check_date")})
    rows = [r for r in rows if all(facet(r, k) == v for k, v in filters.items())]
    return rows, opts


def edit(store, view, rid, field, value):
    with store.tx(bump=True) as con:
        _edit(store, con, view, rid, field, value)


def batch_edit(store, body):
    view, changes = body.get("view"), body.get("changes")
    if view not in ("ledger", "cloud", "migration") or not isinstance(changes, dict) or not changes:
        raise UserError("请指定列表和编辑字段")
    ids = ledger.selection(body, "ids")
    with store.tx(bump=True) as con:
        sched = migration.schedule(store) if view == "migration" else None
        for rid in ids:
            for field, value in changes.items():
                _edit(store, con, view, rid, field, value, sched)
    return dict(ok=True, count=len(ids))


def _edit(store, con, view, rid, field, value, sched=None):
    if view not in VIEWS and view != "asset":
        raise UserError("没有这个列表")
    value = text(value) or None
    if value and len(value) > 2000:
        raise UserError("内容过长")
    if view == "asset":
        if field not in ("remark", "asset_status") or field == "asset_status" and value not in ("在线", "离线", "下线", cmdb.PENDING):
            raise UserError("这个字段不能编辑")
        sql, args = "UPDATE cmdb_assets SET %s=? WHERE id=?" % field, (value, rid)
    else:
        col = next((c for c in VIEWS[view]["cols"] if c["k"] == field and c.get("edit")), None)
        if not col:
            raise UserError("这个字段不能编辑")
        if col.get("options") and value not in col["options"]:
            raise UserError("取值不在允许范围内")
        if view == "migration":
            if rid not in (sched if sched is not None else migration.schedule(store)):
                raise UserError("迁移表里没有这台主机")
            name = {"owner": "owner_override", "business": "business_override"}.get(field, field)
            con.execute("INSERT OR IGNORE INTO migration_progress(ip) VALUES(?)", (rid,))
            con.execute("UPDATE migration_progress SET %s=? WHERE ip=?" % name, (value, rid))
            return
        sql, args = "UPDATE %s SET %s=? WHERE ip=?" % ({"ledger": "host_ledger", "cloud": "cloud_anomalies"}[view], field), (value, rid)
    if con.execute(sql, args).rowcount != 1:
        raise UserError("记录不存在，请刷新后重试")
    if view == "asset" and field == "asset_status":
        a = con.execute("SELECT * FROM cmdb_assets WHERE id=?", (rid,)).fetchone()
        from .common import now
        con.execute("INSERT INTO cmdb_change_log(asset_id,asset_type,name,ip,action,field,new_value,created_at) VALUES(?,?,?,?,'手工','状态',?,?)",
                    (rid, a["asset_type"], a["name"], a["primary_ip"], value, now()))

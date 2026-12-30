"""导出：兼容旧格式的两本台账、当前筛选、催装清单、0-IP 周报。"""
import collections
import datetime as dt
import json
import ipaddress
import re

from . import cloud, migration, views
from .common import IP_RE, UserError, ip_sort
from .weekly import new_offline_list
from .xlsx_io import write_workbook


def ledger_book(store):
    sheets = [("周汇总", [["检查日期", "总纳管", "在线", "离线", "在线率", "新纳管", "下线", "新增离线", "恢复在线", "来源文件"]] +
               [[r[k] for k in ("check_date", "total", "online", "offline", "rate", "added", "gone", "new_offline", "recovered", "source")]
                for r in store.rows("SELECT * FROM weekly_snapshots ORDER BY check_date")])]
    keys = ("ip", "grp", "first_date", "last_check", "status", "last_online", "off_streak", "off_total", "offline_reason", "owner", "remark", "platform")
    sheets.append(("台账", [["IP", "工作组", "首次纳管日期", "最近检查日期", "当前状态", "最后在线时间", "连续离线周数", "累计离线周数", "离线原因", "负责人", "备注", "平台"]] +
                   [[r[k] for k in keys] for r in sorted(store.rows("SELECT * FROM host_ledger"), key=lambda r: ip_sort(r["ip"]))]))
    sheets.append(("离线分类", [["IP", "离线分类"]] + [[r["ip"], r["offline_category"]]
                   for r in store.rows("SELECT ip,offline_category FROM host_ledger WHERE offline_category IS NOT NULL")]))
    days = collections.OrderedDict()
    for r in store.rows("SELECT * FROM offline_traces ORDER BY check_date,grp,ip"):
        days.setdefault(r["check_date"], []).append([r[k] for k in ("check_date", "ip", "grp", "last_online", "days", "kind", "reason")])
    multi = len({d[:4] for d in days}) > 1
    for d, rows in days.items():
        name = "离线留痕-" + (d[2:4] if multi else "") + d[5:7] + d[8:10]
        sheets.append((name, [["检查日期", "IP", "工作组", "最后在线时间", "离线天数", "类型", "离线原因(当时)"]] + rows))
    sheets.append(("云上异常跟踪", [["IP", "主机名", "系统", "类型", "首次登记", "最近确认", "当前状态", "离线/关机原因", "负责人", "处理进展", "备注"]] +
                   [[r[k] for k in ("ip", "hostname", "os", "kind", "first_seen", "last_seen", "status", "reason", "owner", "progress", "remark")]
                    for r in views.load(store, "cloud")]))
    sheets.append(_archive(store, "ledger", ["归档日期", "IP", "工作组", "原状态", "离线原因", "说明"]))
    return write_workbook(sheets)


def _archive(store, scope, head):
    raw = []
    for a in store.rows("SELECT * FROM archived_offline_hosts WHERE scope=? ORDER BY rowid", (scope,)):
        r = json.loads(a["raw_json"])
        if scope == "ledger" and r.get("ip"):
            r.update(IP=a["ip"], 归档日期=a["archived_date"], 工作组=a["grp"], 原状态=r.get("status"), 离线原因=a["reason"])
            if isinstance(r.get("aliases"), list):
                r["aliases"] = json.dumps(r["aliases"])
        raw.append(r)
    head = list(dict.fromkeys(head + [k for r in raw for k in r]))
    return "已下线删除归档", [head] + [[r.get(k) for k in head] for r in raw]


def migration_book(store):
    rows = migration.detail(store)
    z = migration.by_group(rows)
    table = [["区域(工作组)", "迁移表总数", "已安装", "未安装", "完成率", "已装中今天在线", "未装有问题"]]
    table += [[g, t, a, t - a, round(a / t, 4), on, bad] for g, (t, a, on, bad) in z]
    if z:
        t, a, on, bad = (sum(v[i] for _, v in z) for i in range(4))
        table.append(["合计", t, a, t - a, round(a / t, 4), on, bad])
    hist = [["检查日期", "迁移表总数", "已安装", "未安装", "完成率", "较上次新装", "迁移表外新装"]] + [
        [r[k] for k in ("check_date", "total", "installed", "pending", "rate", "new_installed", "extra")]
        for r in store.rows("SELECT * FROM migration_history ORDER BY check_date")]
    keys = ("ip", "hostname", "grp", "batch", "plan_done", "business", "owner", "state", "change", "install_time", "last_online", "online_today",
            "note", "chk", "migration_issue", "progress", "planned_date", "notify_status")
    head = ["IP", "主机名", "工作组", "迁移批次", "计划完成", "业务名称", "业务责任人", "新平台状态", "变化", "安装时间", "最后在线时间", "今天在线",
            "排期表_安装进度备注", "核对", "迁移问题", "处理进展", "计划安装日期", "通知状态"]
    extra = sorted(store.rows("SELECT * FROM migration_extra_hosts"), key=lambda r: ip_sort(r["ip"]))
    return write_workbook([("汇总", table), ("进度历史", hist), ("明细", [head] + [[r[k] for k in keys] for r in rows]),
                           ("迁移表外新装", [["主显示IP", "主机名", "工作组", "操作系统", "安装时间", "最后在线时间", "当月是否在线"]] + [list(r.values()) for r in extra]),
                           _archive(store, "migration", ["删除日期", "删除原因", "IP"])])


def view_book(store, view, q, filters, asset_type=None):
    rows, _ = views.query(store, view, q, filters, asset_type)
    title = views.VIEWS[view]["title"]
    if view == "cmdb":  # 按资产类分表导出原始列，可再导回
        by = collections.OrderedDict()
        for r in rows:
            by.setdefault(r["asset_type"], []).append(json.loads(r["raw_json"]))
        sheets = []
        for t, raw in by.items():
            head = json.loads(store.meta("cmdb_heads:" + t, "[]"))
            head = head + [k for k in dict.fromkeys(k for r in raw for k in r) if k not in head]
            sheets.append((t, [head] + [[r.get(k) for k in head] for r in raw]))
        return write_workbook(sheets or [(title, [["无数据"]])])
    cols = views.VIEWS[view]["cols"]
    main = [[c["label"] for c in cols]] + [[r.get(c["k"]) for c in cols] for r in rows]
    sheets = [(title, main)]
    if view == "migration":
        todo = [r for r in rows if r["state"] == "未安装"]
        sheets = [("催装清单", [main[0]] + [[r.get(c["k"]) for c in cols] for r in todo])]
        for label, key in (("按责任人", "owner"), ("按区域", "grp")):
            n = collections.Counter(r[key] or "（未填）" for r in todo)
            sheets.append((label, [[label[1:], "未安装台数"]] + [list(x) for x in n.most_common()]))
    return write_workbook(sheets)


def cloud_for(store, day):
    """周报用的云上快照：最新一期周检取最新数据，历史周取该周内的数据。"""
    nxt = store.scalar("SELECT MIN(check_date) FROM weekly_snapshots WHERE check_date>?", (day,))
    if nxt:
        return store.one("SELECT * FROM cloud_snapshots WHERE check_date>=? AND check_date<? ORDER BY check_date DESC LIMIT 1", (day, nxt))
    return store.one("SELECT * FROM cloud_snapshots ORDER BY check_date DESC LIMIT 1")


def _check_report(value):
    if IP_RE.search(value) or re.search(r"(?<!\d)\d{1,3}(?:\.\d{1,3}){3}(?!\d)", value):
        raise UserError("周报包含 IP，请检查周期、工作组、离线分类和云上类型")
    for token in re.findall(r"[a-fA-F0-9:]{2,}", value):
        if token.count(":") < 2:
            continue
        try:
            ipaddress.IPv6Address(token)
        except ValueError:
            continue
        raise UserError("周报包含 IPv6 地址，已拦截")


def weekly_text(store, day=None, report=None):
    day = day or store.scalar("SELECT MAX(check_date) FROM weekly_snapshots")
    s = store.one("SELECT * FROM weekly_snapshots WHERE check_date=?", (day,)) if day else None
    c = cloud_for(store, day)
    if not s and not c:
        return ""
    out = ["主机安全周检（%s）" % (day or c["check_date"])]
    if s:
        p = store.one("SELECT * FROM weekly_snapshots WHERE check_date<? ORDER BY check_date DESC LIMIT 1", (day,))
        rate = s["online"] / s["total"] if s["total"] else 0
        line = "云下主机：总纳管 %d 台，在线 %d 台，离线 %d 台，在线率 %.1f%%" % (s["total"], s["online"], s["offline"], rate * 100)
        if p and p["total"] and p["online"] is not None:
            line += "，较上次 %+.1f 个百分点" % ((rate - p["online"] / p["total"]) * 100)
        out.append(line + "。")
        changes = (s["added"], s["gone"], s["new_offline"], s["recovered"])
        if None not in changes:
            out.append("本周变化：新纳管 %d 台，下线 %d 台，新增离线 %d 台，恢复在线 %d 台。" % changes)
        n = collections.Counter(r["grp"] or "未分组" for r in new_offline_list(store, day))
        if n:
            out.append("新增离线分布：" + "，".join("%s %d 台" % x for x in n.most_common()) + "。")
        m = store.one("SELECT * FROM migration_history WHERE check_date<=? ORDER BY check_date DESC LIMIT 1", (day,))
        if m:
            line = "亚信信舱（云主机安全）迁移：应装 %d 台，已装 %d 台，未装 %d 台，完成率 %.1f%%" % (m["total"], m["installed"], m["pending"], m["rate"] * 100)
            out.append(line + ("，本次新装 %d 台。" % m["new_installed"] if m["new_installed"] is not None else "。"))
    if c:
        line = "云上主机%s：总实例 %d 台，在线 %d 台，离线 %d 台，关机 %d 台" % (
            "（数据日期 %s）" % c["check_date"] if c["check_date"] != day else "", c["total"], c["online"], c["offline"], c["stopped"])
        if c["added"] is not None and c["recovered"] is not None:
            line += "；本次新增异常 %d 台，恢复待确认 %d 台" % (c["added"], c["recovered"])
        out.append(line + "。")
    report = report or weekly_table(store, day)
    out.extend(row[1] + "：" + row[-1] for row in report["table_rows"])
    t = "\n".join(out)
    _check_report(t)
    return t


def weekly_table(store, day=None, period=None):
    day = day or store.scalar("SELECT MAX(check_date) FROM weekly_snapshots")
    local = store.one("SELECT * FROM weekly_snapshots WHERE check_date=?", (day,))
    remote = cloud_for(store, day)
    end = day or (remote and remote["check_date"])
    period = (period or "").strip()
    if end and not period:
        try:
            date = dt.date.fromisoformat(end)
        except ValueError:
            raise UserError("检查日期无效")
        period = (date - dt.timedelta(days=date.weekday())).strftime("%Y.%m.%d") + date.strftime("-%m.%d")
    rows, warnings = [], []

    if store.scalar("SELECT 1 FROM weekly_snapshots WHERE check_date>? LIMIT 1", (day,)):
        warnings.append("历史周报的台数来自所选快照，原因分布来自当前台账和异常记录。")

    def add(label, name, snap, bad, sentence):
        total, online = snap["total"], snap["online"]
        rate = round(online / total * 100) if total else 0
        rows.append([label, name, total, online, bad, f"{rate}%", sentence])

    counts = collections.Counter()
    scans = 0
    for r in store.rows("SELECT offline_category,offline_reason FROM host_ledger WHERE status='离线'"):
        category = (r["offline_category"] or "").strip() or "未分类"
        counts[category] += 1
        if category == "关机" and "漏扫机正常关机" in (r["offline_reason"] or ""):
            scans += 1
    if local:
        parts = []
        for category, n in counts.most_common():
            part = f"{category} {n} 台"
            if category == "关机" and scans:
                part += f"（含漏扫机正常关机 {scans} 台）"
            parts.append(part)
        sentence = "离线原因主要为" + "、".join(parts) + "。" if parts else "暂无离线明细。"
        if sum(counts.values()) != local["offline"]:
            warnings.append("当前台账离线明细与检查快照不一致，台数按快照统计。")
        add(period, "安全狗", local, local["offline"], sentence)
    if remote:
        bad = remote["offline"] + remote["stopped"]
        kinds = collections.Counter()
        labels = {cloud.KIND_BARE: "未受保护", cloud.KIND_OFF: "离线"}
        for r in store.rows("SELECT kind FROM cloud_anomalies WHERE status=?", (cloud.OPEN,)):
            kinds[labels.get(r["kind"], r["kind"] or "未分类")] += 1
        if kinds and sum(kinds.values()) != bad:
            warnings.append("当前云上异常明细与快照不一致，台数按快照统计。")
        if not kinds:
            kinds.update({"离线": remote["offline"], "关机": remote["stopped"]})
        sentence = "、".join(f"{k} {n} 台" for k, n in kinds.most_common() if n)
        add("", "安骑士", remote, bad, sentence + "，待确认处理" if bad else "全部在线，无异常")
    for value in [period] + [r[-1] for r in rows]:
        _check_report(value)
        if any(ch in value for ch in "\t\r\n"):
            raise UserError("周报包含 IP 或分隔符，请检查周期、离线分类和云上类型")
    table_text = "\n".join("\t".join(map(str, r)) for r in rows)
    _check_report(table_text)
    return dict(period=period, table_rows=rows, table_text=table_text,
                unclassified_offline=counts["未分类"], report_warnings=warnings)

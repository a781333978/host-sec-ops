"""首次导入历史大表：主机纳管台账、迁移进度台账、排期表、CMDB、排除名单。"""
import json

from . import cloud, cmdb, migration
from .common import UserError, iso_day, ips, none, text, to_int, to_rate, valid_ip
from .weekly import NEW, OLD, platform_label
from .xlsx_io import read_workbook, table

LABEL = {"ledger": "主机纳管台账", "migration": "迁移进度台账", "schedule": "迁移排期表", "cmdb": "CMDB 全量资产", "exclude": "排除名单"}


def parse_exclude(s):
    out, note = {}, ""
    for line in s.splitlines():
        line = line.strip()
        if line.startswith("#"):
            note = line.lstrip("# ").strip()
        elif line:
            ip = line.split()[0]
            if valid_ip(ip):
                out[ip] = none(line[len(ip):].strip(" #"))
    return out


def load(store, files):
    out, rest = {}, []

    def put(kind, value):
        if kind in out:
            raise UserError("「%s」拖入了两份，请只保留一份" % LABEL[kind])
        out[kind] = value

    for name, data in files:
        low = name.lower()
        if low.endswith(".txt"):
            for enc in ("utf-8-sig", "gb18030"):
                try:
                    put("exclude", parse_exclude(data.decode(enc)))
                    break
                except UnicodeDecodeError:
                    continue
            continue
        if not low.endswith(".xlsx"):
            raise UserError("不支持的文件：%s" % name)
        book = read_workbook(data)
        if {"台账", "周汇总"} <= set(book):
            put("ledger", book)
        elif {"明细", "进度历史"} <= set(book):
            put("migration", book)
        elif "主机迁移明细" in book:
            put("schedule", book)
        else:
            rest.append((name, data))
    if rest:
        put("cmdb", cmdb.load(store, rest))
    if "ledger" in out and store.scalar("SELECT COUNT(*) FROM host_ledger"):
        raise UserError("当前库已有主机台账，历史台账只能导入空库；请切换到新的数据目录，或先恢复到初始备份")
    if "migration" in out and store.scalar("SELECT COUNT(*) FROM migration_progress"):
        raise UserError("当前库已有迁移进度，历史迁移台账只能导入空库")
    return out


def _body(book, name):
    return table(book.get(name, []))[1]


def preview(store, loaded):
    items = []
    for k in ("exclude", "ledger", "schedule", "migration", "cmdb"):
        if k not in loaded:
            continue
        v = loaded[k]
        if k == "exclude":
            d = "%d 个 IP" % len(v)
        elif k == "ledger":
            traces = [n for n in v if n.startswith("离线留痕")]
            d = "台账 %d 台，周汇总 %d 期，离线留痕 %d 期，云上异常 %d 条，归档 %d 台" % (
                len(_body(v, "台账")), len(_body(v, "周汇总")), len(traces), len(_body(v, "云上异常跟踪")), len(_body(v, "已下线删除归档")))
        elif k == "schedule":
            d = "主机迁移明细 %d 行（整表替换排期，手填进度保留）" % len(_body(v, "主机迁移明细"))
        elif k == "migration":
            d = "明细 %d 台，进度历史 %d 期，归档 %d 台" % (len(_body(v, "明细")), len(_body(v, "进度历史")), len(_body(v, "已下线删除归档")))
        else:
            d = "%d 类资产，共 %d 行" % (len(v["types"]), sum(len(x) for x in v["types"].values()))
            if v["ignored"]:
                d += "；未识别的工作表：" + "、".join(v["ignored"])
        items.append({"kind": k, "label": LABEL[k], "detail": d})
    return items


def _platform(v):
    s = text(v)
    return platform_label({p for p in (NEW, OLD) if p in s}) or None


def apply(con, store, loaded, batch):
    if "exclude" in loaded:
        con.executemany("INSERT OR IGNORE INTO excluded_ips VALUES(?,?,'导入')", list(loaded["exclude"].items()))
    if "ledger" in loaded:
        _ledger(con, loaded["ledger"])
    if "schedule" in loaded:
        b = loaded["schedule"]
        sched = migration.parse_schedule(_body(b, "主机迁移明细"))
        if not sched:
            raise UserError("排期表「主机迁移明细」里没有有效 IP")
        migration.apply_schedule(con, sched, {n: r for n, r in b.items() if n != "主机迁移明细"})
    if "migration" in loaded:
        _migration(con, loaded["migration"])
    if "cmdb" in loaded:
        empty = not store.scalar("SELECT COUNT(*) FROM cmdb_assets")
        cmdb.apply(con, cmdb.compute(store, loaded["cmdb"]), batch, initial=empty)


def _ledger(con, b):
    categories = {text(r.get("IP")): none(r.get("离线分类")) for r in _body(b, "离线分类")}
    for r in _body(b, "台账"):
        ip = text(r.get("IP"))
        if not valid_ip(ip):
            continue
        con.execute("INSERT OR REPLACE INTO host_ledger VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL,?,?,?,?)",
                    (ip, none(r.get("工作组")), iso_day(r.get("首次纳管日期")), iso_day(r.get("最近检查日期")), none(r.get("当前状态")),
                     none(r.get("最后在线时间")), to_int(r.get("连续离线周数")) or 0, to_int(r.get("累计离线周数")) or 0, _platform(r.get("平台")),
                     none(r.get("离线原因")), none(r.get("负责人")), none(r.get("备注")), categories.get(ip) or none(r.get("离线分类"))))
        con.execute("INSERT OR IGNORE INTO host_ips VALUES(?,?)", (ip, ip))
    for r in _body(b, "周汇总"):
        day = iso_day(r.get("检查日期"))
        if day:
            src = next((r[k] for k in r if k.startswith("来源")), None)
            con.execute("INSERT OR REPLACE INTO weekly_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,1)",
                        (day,) + tuple(to_int(r.get(k)) for k in ("总纳管", "在线", "离线")) + (to_rate(r.get("在线率")),) +
                        tuple(to_int(r.get(k)) for k in ("新纳管", "下线", "新增离线", "恢复在线")) + (none(src),))
    for n in b:
        if n.startswith("离线留痕"):
            for r in _body(b, n):
                day, ip = iso_day(r.get("检查日期")), text(r.get("IP"))
                if day and ip:
                    why = next((r[k] for k in r if k.startswith("离线原因")), None)
                    con.execute("INSERT OR REPLACE INTO offline_traces VALUES(?,?,?,?,?,?,?)",
                                (day, ip, none(r.get("工作组")), none(r.get("最后在线时间")), to_int(r.get("离线天数")), none(r.get("类型")), none(why)))
    for r in _body(b, "云上异常跟踪"):
        for ip in ips(r.get("IP"))[:1]:
            why = next((r[k] for k in r if "原因" in k), None)
            con.execute("INSERT OR REPLACE INTO cloud_anomalies VALUES(?,?,?,?,?,?,?,NULL,NULL,'ledger',?,?,?,?)",
                        (ip, none(r.get("主机名")), none(r.get("系统")), none(r.get("类型")), iso_day(r.get("首次登记")), iso_day(r.get("最近确认")),
                         cloud.norm_status(r.get("当前状态")), none(why), none(r.get("负责人")), none(r.get("处理进展")), none(r.get("备注"))))
    for r in _body(b, "已下线删除归档"):
        for ip in ips(r.get("IP"))[:1]:
            con.execute("INSERT OR REPLACE INTO archived_offline_hosts VALUES('ledger',?,?,?,?,?)",
                        (ip, iso_day(r.get("归档日期")), none(r.get("工作组")), none(r.get("离线原因")), json.dumps(r, ensure_ascii=False)))


def _migration(con, b):
    done = []
    for r in _body(b, "明细"):
        ip = text(r.get("IP"))
        if not valid_ip(ip):
            continue
        inst = text(r.get("新平台状态")) == "已安装"
        if inst:
            done.append(ip)
        con.execute("""INSERT OR REPLACE INTO migration_progress(ip,installed,change,install_time,last_online,online_today,chk,
            migration_issue,progress,planned_date,notify_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (ip, int(inst)) + tuple(none(r.get(k)) for k in ("变化", "安装时间", "最后在线时间", "今天在线", "核对", "迁移问题", "处理进展", "计划安装日期", "通知状态")))
    days = []
    for r in _body(b, "进度历史"):
        day = iso_day(r.get("检查日期"))
        if day:
            days.append(day)
            con.execute("INSERT OR REPLACE INTO migration_history VALUES(?,?,?,?,?,?,?,NULL)",
                        (day,) + tuple(to_int(r.get(k)) for k in ("迁移表总数", "已安装", "未安装")) + (to_rate(r.get("完成率")),) +
                        tuple(to_int(r.get(k)) for k in ("较上次新装", "迁移表外新装")))
    if days:  # 历史只留了合计；明细对应最近一期，作为下次「本次新装」的比较基准
        con.execute("UPDATE migration_history SET installed_ips=? WHERE check_date=?", (json.dumps(done), max(days)))
    con.execute("DELETE FROM migration_extra_hosts")
    for r in _body(b, "迁移表外新装"):
        for ip in ips(r.get("主显示IP"))[:1]:
            con.execute("INSERT INTO migration_extra_hosts VALUES(?,?,?,?,?,?,?)",
                        (ip,) + tuple(none(r.get(k)) for k in ("主机名", "工作组", "操作系统", "安装时间", "最后在线时间", "当月是否在线")))
    for r in _body(b, "已下线删除归档"):
        for ip in ips(r.get("IP"))[:1]:
            con.execute("INSERT OR REPLACE INTO archived_offline_hosts VALUES('migration',?,?,?,?,?)",
                        (ip, iso_day(r.get("删除日期")), none(r.get("工作组")), none(r.get("删除原因")), json.dumps(r, ensure_ascii=False)))

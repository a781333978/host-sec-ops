"""亚信信舱迁移进度。口径同 reference_scripts/迁移进度_ref.py。"""
import collections
import json

from .common import ips, ip_sort, none, text
from .weekly import NEW, excluded

DONE_NOTES = ("已安装", "安装完成")
MANUAL = ("migration_issue", "progress", "planned_date", "notify_status")
NO_GROUP = "（未填工作组）"


def skip_ips(store):
    return excluded(store) | {r["ip"] for r in store.rows("SELECT ip FROM archived_offline_hosts WHERE scope='migration'")}


def schedule(store):
    skip = skip_ips(store)
    return {r["ip"]: r for r in store.rows("SELECT * FROM migration_schedule") if r["ip"] not in skip}


def compute(store, lists, day):
    """没有信舱导出或没有排期表时返回 None。"""
    rows = [r for f in lists if f["platform"] == NEW for r in f["rows"] if text(r.get("主显示IP"))]
    sched = schedule(store)
    if not rows or not sched:
        return None
    last = store.scalar("SELECT MAX(check_date) FROM migration_history")
    if last and day < last:
        return {"skipped": "迁移进度已有 %s 的记录，本次 %s 更早，迁移部分不更新" % (last, day)}
    hit, extra, skip = {}, [], skip_ips(store)
    for h in rows:
        own = set()
        for k in ("主显示IP", "外网IP", "内网IP"):
            own.update(ips(h.get(k)))
        k = [i for i in own if i in sched]
        for i in k:
            hit[i] = h
        if not k and not set(ips(h["主显示IP"])) & skip:
            extra.append(h)
    same = store.one("SELECT * FROM migration_history WHERE check_date=?", (day,))
    base = store.one("SELECT * FROM migration_history WHERE check_date<? AND installed_ips IS NOT NULL ORDER BY check_date DESC LIMIT 1", (day,))
    prog = {r["ip"]: r for r in store.rows("SELECT * FROM migration_progress")}
    if base:
        prev = set(json.loads(base["installed_ips"]))
        fresh = set(hit) - prev
        new_count = len(fresh)
    else:  # 首次导入，或同日重算但上一期没有逐台清单
        prev = {i for i, r in prog.items() if r["installed"]}
        fresh = set(hit) - prev if prev else set()
        new_count = (same["new_installed"] or 0) + len(fresh) if same else None
    out = []
    for ip, d in sched.items():
        h, note = hit.get(ip), text(d["note"])
        chk = "排期表写已装，新平台没找到" if not h and note in DONE_NOTES else None
        issue = None
        if ip not in prog and not h:
            issue = chk or (note if note and note not in DONE_NOTES else None)
        out.append((ip, int(bool(h)), "本次新装" if ip in fresh else None, none(h.get("安装时间")) if h else None,
                    none(h.get("最后在线时间")) if h else None,
                    ("在线" if text(h.get("最后在线时间"))[:10] == day else "离线") if h else None, chk, issue))
    total, inst = len(sched), len(hit)
    return {"summary": {"check_date": day, "total": total, "installed": inst, "pending": total - inst,
                        "rate": round(inst / total, 4), "new_installed": new_count, "extra": len(extra),
                        "mismatch": sum(1 for r in out if r[6])},
            "rows": out, "installed_ips": sorted(hit),
            "extra": [[text(h.get("主显示IP"))] + [none(h.get(k)) for k in ("主机名", "工作组", "操作系统", "安装时间", "最后在线时间", "当月是否在线")] for h in extra]}


def apply(con, plan):
    if not plan or "skipped" in plan:
        return
    con.executemany("""INSERT INTO migration_progress(ip,installed,change,install_time,last_online,online_today,chk,migration_issue)
        VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(ip) DO UPDATE SET installed=excluded.installed,change=excluded.change,
        install_time=excluded.install_time,last_online=excluded.last_online,online_today=excluded.online_today,chk=excluded.chk""", plan["rows"])
    con.execute("DELETE FROM migration_extra_hosts")
    con.executemany("INSERT INTO migration_extra_hosts VALUES(?,?,?,?,?,?,?)", plan["extra"])
    s = plan["summary"]
    con.execute("INSERT OR REPLACE INTO migration_history VALUES(?,?,?,?,?,?,?,?)",
                (s["check_date"], s["total"], s["installed"], s["pending"], s["rate"], s["new_installed"], s["extra"], json.dumps(plan["installed_ips"])))


def parse_schedule(rows):
    out = {}
    for d in rows:
        for ip in ips(d.get("主显示IP")):
            out.setdefault(ip, (ip, none(d.get("主机名")), none(d.get("工作组")), none(d.get("迁移批次")), none(d.get("计划完成")),
                                none(d.get("业务名称")), none(d.get("业务责任人")), none(d.get("安装进度")), json.dumps(d, ensure_ascii=False)))
    return out


def apply_schedule(con, sched, sheets):
    """排期表整表替换；进度与手填内容在另一张表，不受影响。"""
    con.execute("DELETE FROM migration_schedule")
    con.executemany("INSERT INTO migration_schedule VALUES(?,?,?,?,?,?,?,?,?)", sched.values())
    con.execute("DELETE FROM migration_plan_sheets")
    for name, rows in sheets.items():
        con.executemany("INSERT INTO migration_plan_sheets VALUES(?,?,?)", [(name, i, json.dumps(r, ensure_ascii=False)) for i, r in enumerate(rows)])


def detail(store):
    prog = {r["ip"]: r for r in store.rows("SELECT * FROM migration_progress")}
    out = []
    for ip, s in schedule(store).items():
        p = prog.get(ip) or {}
        r = {k: p.get(k) for k in ("change", "install_time", "last_online", "online_today", "chk") + MANUAL}
        r.update(id=ip, ip=ip, hostname=s["hostname"], grp=s["grp"] or NO_GROUP, batch=s["batch"], plan_done=s["plan_done"],
                 business=p.get("business_override") or s["business"], owner=p.get("owner_override") or s["owner"],
                 state="已安装" if p.get("installed") else "未安装", note=s["note"])
        out.append(r)
    return sorted(out, key=lambda r: ip_sort(r["ip"]))


def by_group(rows):
    z = collections.OrderedDict()
    for r in rows:
        g = z.setdefault(r["grp"], [0, 0, 0, 0])
        g[0] += 1
        if r["state"] == "已安装":
            g[1] += 1
            g[2] += r["online_today"] == "在线"
        elif r["migration_issue"] or r["note"]:
            g[3] += 1
    return sorted(z.items(), key=lambda x: (-x[1][1] / x[1][0], -x[1][0]))

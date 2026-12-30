"""每周五主机存活周检：识别导出表、合并去重、分类变化、入库。口径同 reference_scripts/纳管匹配_ref.py。"""
import collections
import datetime as dt
import json

from .common import UserError, iso_day, ips, ip_sort, none, text
from .xlsx_io import read_csv, read_workbook, table, zip_members

NEW, OLD = "新", "旧"
AUTO = ("grp", "first_date", "last_check", "status", "last_online", "off_streak", "off_total", "platform", "hostname", "os")
MANUAL = ("offline_category", "offline_reason", "owner", "remark")


def classify(heads):
    h = set(heads)
    if {"实例ID", "客户端状态", "服务器状态"} <= h:
        return "cloud"
    if {"主显示IP", "最后在线时间"} <= h:
        return NEW if "当月是否在线" in h else OLD
    return None


def load_exports(files):
    """files: [(文件名, bytes)] -> {hosts:[{name,platform,rows}], cloud:[{name,rows}], ignored:[文件名]}"""
    out = {"hosts": [], "cloud": [], "ignored": []}

    def add(name, data, from_zip):
        low = name.lower()
        if not low.endswith((".xlsx", ".csv")) or name.startswith("告警"):
            out["ignored"].append(name)
            return
        book = read_csv(data) if low.endswith(".csv") else read_workbook(data)
        found = False
        for rows in book.values():
            heads, body = table(rows)
            kind = classify(heads)
            if kind == "cloud":
                out["cloud"].append({"name": name, "rows": body})
                found = True
            elif kind and (not from_zip or name.startswith("主机列表")):
                out["hosts"].append({"name": name, "platform": kind, "rows": body})
                found = True
        if not found:
            out["ignored"].append(name)

    for name, data in files:
        if name.lower().endswith(".zip"):
            for n, b in zip_members(data):
                add(n, b, True)
        else:
            add(name, data, False)
    if not out["hosts"] and not out["cloud"]:
        raise UserError("没有识别到主机列表或云上安骑士导出，请确认拖入的是控制台导出文件")
    for p in (NEW, OLD):
        if sum(h["platform"] == p for h in out["hosts"]) > 1:
            raise UserError("同一平台出现了两份主机列表，请只保留本周的一份")
    if len(out["cloud"]) > 1:
        raise UserError("云上安骑士导出有多份，请只保留最新的一份")
    return out


def guess_day(hosts):
    return max((iso_day(text(r.get("最后在线时间"))[:10]) for h in hosts for r in h["rows"]), default="")


def excluded(store):
    return {r["ip"] for r in store.rows("SELECT ip FROM excluded_ips")}


def merge(lists, skip):
    hosts = {}
    for f in lists:
        for r in f["rows"]:
            ip = text(r.get("主显示IP"))
            if not ip or ip in skip:
                continue
            lo, g = text(r.get("最后在线时间")), none(r.get("工作组"))
            cur = hosts.setdefault(ip, {"lo": None, "g": None, "p": set(), "name": None, "os": None, "ips": {ip}})
            newer = cur["lo"] is None or lo > cur["lo"]
            if newer:
                cur["lo"] = lo
            for k, v in (("g", g), ("name", none(r.get("主机名"))), ("os", none(r.get("操作系统")))):
                if v and (newer or not cur[k]):
                    cur[k] = v
            cur["p"].add(f["platform"])
            for k in ("外网IP", "内网IP"):
                cur["ips"].update(ips(r.get(k)))
    return hosts


def platform_label(p):
    return "+".join(x for x in (NEW, OLD) if x in p)


def compute(store, lists, day):
    """只读计算，返回完整入库计划。同日重导时以导入前状态为基准。"""
    snap = store.one("SELECT * FROM weekly_snapshots WHERE check_date=?", (day,))
    last = store.scalar("SELECT MAX(check_date) FROM weekly_snapshots")
    if last and day < last:
        raise UserError("已有 %s 的周检，不能补导更早的 %s（会打乱连续离线周数）" % (last, day))
    if snap and snap["legacy"]:
        raise UserError("%s 是初始化时带入的历史数据，不能重算；请核对检查日期" % day)
    ledger = {r["ip"]: r for r in store.rows("SELECT * FROM host_ledger")}
    before = {}
    if snap:
        for r in store.rows("SELECT ip,before_json FROM host_weekly_state WHERE check_date=?", (day,)):
            before[r["ip"]] = json.loads(r["before_json"]) if r["before_json"] else None
    prior = {}
    for ip, r in ledger.items():
        b = before.get(ip, "keep")
        if b == "keep":
            prior[ip] = {k: r[k] for k in AUTO}
        elif b is not None:
            prior[ip] = b
    hosts = merge(lists, excluded(store))
    if not hosts:
        raise UserError("主机列表里没有有效的主显示IP")
    stat = collections.Counter()
    rows, traces, state = [], [], []
    for ip, h in hosts.items():
        p = prior.get(ip)
        prev = p["status"] if p else None
        on = h["lo"][:10] == day
        n = dict(p or {"first_date": day, "off_streak": 0, "off_total": 0, "grp": None, "hostname": None, "os": None})
        n.update(ip=ip, grp=h["g"] or n["grp"], hostname=h["name"] or n["hostname"], os=h["os"] or n["os"],
                 last_check=day, status="在线" if on else "离线", last_online=h["lo"], platform=platform_label(h["p"]))
        change = ""
        if p is None:
            stat["added"] += 1
            change = "新纳管"
        if on:
            n["off_streak"] = 0
            if prev in ("离线", "下线"):
                stat["recovered"] += 1
                change = "恢复在线"
        else:
            n["off_streak"] = (n["off_streak"] or 0) + 1 if prev in ("离线", "下线") else 1
            n["off_total"] = (n["off_total"] or 0) + 1
            kind = "首次发现" if prev is None else "新增离线" if prev == "在线" else "持续离线"
            if prev == "在线":
                stat["new_offline"] += 1
                change = "新增离线"
            try:
                days = (dt.date.fromisoformat(day) - dt.date.fromisoformat(h["lo"][:10])).days
            except ValueError:
                days = None
            traces.append((day, ip, n["grp"], h["lo"], days, kind, (ledger.get(ip) or {}).get("offline_reason")))
        rows.append(n)
        state.append((day, ip, json.dumps(p, ensure_ascii=False) if p else None, n["status"], change))
    for ip, p in prior.items():
        if ip in hosts:
            continue
        if p["status"] != "下线":
            stat["gone"] += 1
            rows.append(dict(p, ip=ip, status="下线", last_check=day))
            state.append((day, ip, json.dumps(p, ensure_ascii=False), "下线", "下线"))
        elif ip in before:
            rows.append(dict(p, ip=ip))
    # 首次导入时新增、重导后又消失的：没写过手填内容就删掉，写过则留档为下线
    drop = []
    for ip, b in before.items():
        if b is None and ip not in hosts and ip in ledger:
            r = ledger[ip]
            if any(r[k] for k in MANUAL):
                rows.append(dict({k: r[k] for k in AUTO}, ip=ip, status="下线"))
                state.append((day, ip, None, "下线", ""))
            else:
                drop.append(ip)
    online = sum(h["lo"][:10] == day for h in hosts.values())
    prev = store.one("SELECT * FROM weekly_snapshots WHERE check_date<? ORDER BY check_date DESC LIMIT 1", (day,))
    s = {"check_date": day, "total": len(hosts), "online": online, "offline": len(hosts) - online,
         "rate": round(online / len(hosts), 4), "added": stat["added"], "gone": stat["gone"],
         "new_offline": stat["new_offline"], "recovered": stat["recovered"],
         "source": " + ".join(f["name"] for f in lists)}
    warn = []
    have = {f["platform"] for f in lists}
    for p, label in ((NEW, "亚信信舱"), (OLD, "安全狗")):
        if p not in have:
            warn.append("本次没有%s的主机列表，只在该平台的主机会被判为下线" % label)
    if online == 0:
        warn.append("没有一台主机的最后在线日期等于 %s，请核对检查日期" % day)
    if prev and stat["gone"] > max(20, prev["total"] * 0.1):
        warn.append("本次将有 %d 台判为下线，数量异常，请确认导出是否完整" % stat["gone"])
    arch = {r["ip"] for r in store.rows("SELECT ip FROM archived_offline_hosts WHERE scope='ledger'")}
    if arch & set(hosts):
        warn.append("%d 台已归档主机重新出现，会按新纳管处理" % len(arch & set(hosts)))
    return {"summary": s, "previous": prev, "overwrite": bool(snap), "warnings": warn, "rows": rows, "traces": traces,
            "state": state, "drop": drop, "host_ips": {ip: h["ips"] for ip, h in hosts.items()}}


def apply(con, plan):
    day = plan["summary"]["check_date"]
    con.execute("DELETE FROM host_weekly_state WHERE check_date=?", (day,))
    con.execute("DELETE FROM offline_traces WHERE check_date=?", (day,))
    for ip in plan["drop"]:
        con.execute("DELETE FROM host_ledger WHERE ip=?", (ip,))
        con.execute("DELETE FROM host_ips WHERE ip=?", (ip,))
    cols = ("ip",) + AUTO
    con.executemany(
        "INSERT INTO host_ledger(%s) VALUES(%s) ON CONFLICT(ip) DO UPDATE SET %s" % (
            ",".join(cols), ",".join("?" * len(cols)), ",".join("%s=excluded.%s" % (c, c) for c in AUTO)),
        [[r.get(c) for c in cols] for r in plan["rows"]])
    for ip, s in plan["host_ips"].items():
        con.execute("DELETE FROM host_ips WHERE ip=?", (ip,))
        con.executemany("INSERT INTO host_ips VALUES(?,?)", [(ip, x) for x in s])
    con.executemany("INSERT INTO host_weekly_state VALUES(?,?,?,?,?)", plan["state"])
    con.executemany("INSERT INTO offline_traces VALUES(?,?,?,?,?,?,?)", plan["traces"])
    s = plan["summary"]
    keys = list(s)
    con.execute("INSERT OR REPLACE INTO weekly_snapshots(%s,legacy) VALUES(%s,0)" % (",".join(keys), ",".join("?" * len(keys))),
                [s[k] for k in keys])


def new_offline_list(store, day):
    rows = store.rows("""SELECT t.ip,t.grp,t.last_online,t.days,l.hostname,l.offline_category,l.offline_reason,l.owner FROM offline_traces t
        LEFT JOIN host_ledger l ON l.ip=t.ip WHERE t.check_date=? AND t.kind IN('新增离线','首次发现')""", (day,))
    return sorted(rows, key=lambda r: (r["grp"] or "", ip_sort(r["ip"])))

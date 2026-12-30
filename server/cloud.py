"""云上安骑士：导入、异常比对、手工登记。"""
import json
import re

from .common import UserError, iso_day, ips, linkable, none, text

OPEN, WAIT, CLOSED = "持续异常", "已恢复待确认", "已恢复"
KIND_STOP, KIND_OFF, KIND_BARE = "关机", "云上离线", "云上未受保护"


def day_from_name(name):
    m = re.search(r"20\d{6}|20\d\d-\d\d-\d\d", name)
    return iso_day(m[0]) if m else ""


def parse(rows):
    out = {}
    for r in rows:
        iid = text(r.get("实例ID"))
        own = ips(r.get("私网IP")) + ips(r.get("IP列表")) + ips(r.get("公网IP"))
        own = [i for i in dict.fromkeys(own) if linkable(i)]
        if not iid or not own:
            continue
        client, server = text(r.get("客户端状态")), text(r.get("服务器状态"))
        state = KIND_STOP if server.lower() != "running" else KIND_OFF if client.lower() != "online" else "在线"
        out[iid] = {"instance_id": iid, "ip": own[0], "ips": own, "name": none(r.get("实例名称")), "os": none(r.get("操作系统类型")),
                    "client_status": client, "server_status": server, "vpc": none(r.get("所属vpc")), "region": none(r.get("region名称")),
                    "state": state, "raw": r}
    if not out:
        raise UserError("云上安骑士导出里没有有效实例")
    return out


def compute(store, inst, day, source):
    last = store.scalar("SELECT MAX(check_date) FROM cloud_snapshots")
    if last and day < last:
        raise UserError("云上安骑士已有 %s 的数据，不能导入更早的 %s" % (last, day))
    known = {r["ip"]: r for r in store.rows("SELECT * FROM cloud_anomalies")}
    by_ip = {i["ip"]: i for i in inst.values()}
    bad = {ip: i for ip, i in by_ip.items() if i["state"] != "在线"}
    added, updated, recovered, drop = [], [], [], []
    for ip, i in bad.items():
        k = known.get(ip)
        observed = "%s / %s" % (i["client_status"], i["server_status"])
        # 「未受保护」是人工判断，仍异常时不改类型
        kind = KIND_BARE if k and k["kind"] == KIND_BARE else i["state"]
        (updated if k else added).append({"ip": ip, "hostname": i["name"], "os": i["os"], "kind": kind, "observed": observed,
                                          "reopened": bool(k) and k["status"] != OPEN})
    for ip, k in known.items():
        if ip in bad or k["status"] == CLOSED or (k["status"] == WAIT and k["recovered_date"] != day):
            continue
        i = by_ip.get(ip)
        manual = any(k[f] for f in ("reason", "owner", "progress", "remark"))
        if k["origin"] == "import" and k["first_seen"] == day and not manual:
            drop.append(ip)  # 同日重导后不再异常，说明是上一份文件的误报
        else:
            recovered.append({"ip": ip, "hostname": k["hostname"], "observed": "%s / %s" % (i["client_status"], i["server_status"]) if i else "本期导出未见"})
    n = len(inst)
    stop = sum(i["state"] == KIND_STOP for i in inst.values())
    off = sum(i["state"] == KIND_OFF for i in inst.values())
    first_today = sum(1 for u in updated if known[u["ip"]]["first_seen"] == day and known[u["ip"]]["origin"] == "import")
    return {"summary": {"check_date": day, "total": n, "online": n - stop - off, "offline": off, "stopped": stop,
                        "abnormal": stop + off, "added": len(added) + first_today, "recovered": len(recovered), "source": source},
            "updated_count": len(updated) - first_today, "overwrite": last == day,
            "instances": inst, "added": added, "updated": updated, "recovered": recovered, "drop": drop}


def apply(con, plan):
    s, day = plan["summary"], plan["summary"]["check_date"]
    con.execute("DELETE FROM cloud_instances")
    con.execute("DELETE FROM cloud_instance_ips")
    for i in plan["instances"].values():
        con.execute("INSERT INTO cloud_instances VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (i["instance_id"], i["ip"], i["name"], i["os"], i["client_status"], i["server_status"], i["vpc"], i["region"], i["state"], day,
                     json.dumps(i["raw"], ensure_ascii=False)))
        con.executemany("INSERT INTO cloud_instance_ips VALUES(?,?)", [(i["instance_id"], x) for x in i["ips"]])
    for a in plan["added"]:
        con.execute("INSERT INTO cloud_anomalies(ip,hostname,os,kind,first_seen,last_seen,status,observed,origin) VALUES(?,?,?,?,?,?,?,?,'import')",
                    (a["ip"], a["hostname"], a["os"], a["kind"], day, day, OPEN, a["observed"]))
    for a in plan["updated"]:
        con.execute("""UPDATE cloud_anomalies SET hostname=COALESCE(?,hostname),os=COALESCE(?,os),kind=?,last_seen=?,status=?,
            recovered_date=NULL,observed=? WHERE ip=?""", (a["hostname"], a["os"], a["kind"], day, OPEN, a["observed"], a["ip"]))
    for a in plan["recovered"]:
        con.execute("UPDATE cloud_anomalies SET status=?,recovered_date=?,observed=? WHERE ip=?", (WAIT, day, a["observed"], a["ip"]))
    for ip in plan["drop"]:
        con.execute("DELETE FROM cloud_anomalies WHERE ip=?", (ip,))
    con.execute("INSERT OR REPLACE INTO cloud_snapshots(%s) VALUES(%s)" % (",".join(s), ",".join("?" * len(s))), list(s.values()))


def norm_status(v):
    s = text(v)
    if "恢复" in s:
        return WAIT if "确认" in s else CLOSED
    return OPEN


def add_manual(con, lines, day):
    """手工登记：每行 IP、主机名、系统、类型，用制表符或逗号分隔。返回 (新增, 更新)。"""
    new = upd = 0
    for line in text(lines).splitlines():
        if not line.strip():
            continue
        c = [x.strip() for x in re.split(r"[\t,，]", line)]
        ip = (ips(c[0]) or [None])[0]
        if not ip:
            raise UserError("这一行开头不是 IP：%s" % line[:40])
        c += [""] * (4 - len(c))
        kind = c[3] or KIND_OFF
        if con.execute("SELECT 1 FROM cloud_anomalies WHERE ip=?", (ip,)).fetchone():
            con.execute("""UPDATE cloud_anomalies SET last_seen=?,status=?,recovered_date=NULL,kind=?,
                hostname=COALESCE(NULLIF(?,''),hostname),os=COALESCE(NULLIF(?,''),os) WHERE ip=?""", (day, OPEN, kind, c[1], c[2], ip))
            upd += 1
        else:
            con.execute("INSERT INTO cloud_anomalies(ip,hostname,os,kind,first_seen,last_seen,status,origin) VALUES(?,?,?,?,?,?,?,'manual')",
                        (ip, none(c[1]), none(c[2]), kind, day, day, OPEN))
            new += 1
    if not new + upd:
        raise UserError("没有可登记的内容")
    return new, upd

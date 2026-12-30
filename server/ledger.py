"""台账生命周期与历史说明整理。"""
import json
from collections import Counter

from .common import UserError, now, text

CATEGORIES = ["防火墙拦截待开通CMDB", "业务自装/未装离线", "关机", "已装未上线/待排查",
              "待主机组确认", "更换IP/待下线", "其他"]


def flag(body, key):
    value = body.get(key, True)
    if not isinstance(value, bool):
        raise UserError("请传入布尔值：" + key)
    return value


def selection(body, key="ips"):
    values = body.get(key, [body.get("ip")] if key == "ips" else [])
    if not isinstance(values, list) or not values or not all(isinstance(i, str) and i.strip() for i in values):
        raise UserError("请选择记录")
    return list(dict.fromkeys(i.strip() for i in values))


def archived(st):
    rows = st.rows("""SELECT a.*, e.ip IS NOT NULL AS excluded FROM archived_offline_hosts a
                      LEFT JOIN excluded_ips e ON e.ip=a.ip WHERE scope='ledger' ORDER BY archived_date DESC,a.ip""")
    for r in rows:
        raw = json.loads(r.pop("raw_json"))
        r.update(id=r["ip"], status=raw.get("status") or raw.get("原状态"), excluded=bool(r["excluded"]))
    return rows


def archive(st, body):
    ips = selection(body)
    exclude = flag(body, "add_exclude")
    with st.tx(bump=True) as con:
        for ip in ips:
            row = st.one("SELECT * FROM host_ledger WHERE ip=?", (ip,))
            if not row or st.scalar("SELECT 1 FROM archived_offline_hosts WHERE scope='ledger' AND ip=?", (ip,)):
                raise UserError("台账记录不存在或已有同 IP 归档，请核对")
            row["aliases"] = [r["host_ip"] for r in st.rows("SELECT host_ip FROM host_ips WHERE ip=?", (ip,))]
            why = text(body.get("reason")) or row["offline_reason"] or row["offline_category"]
            con.execute("INSERT INTO archived_offline_hosts VALUES('ledger',?,?,?,?,?)",
                        (ip, now()[:10], row["grp"], why, json.dumps(row, ensure_ascii=False)))
            con.execute("DELETE FROM host_ips WHERE ip=?", (ip,))
            con.execute("DELETE FROM host_ledger WHERE ip=?", (ip,))
            if exclude:
                con.execute("INSERT OR REPLACE INTO excluded_ips VALUES(?,?,'归档下线')", (ip, why))
    return dict(ok=True, count=len(ips))


def restore(st, body):
    ips = selection(body)
    remove = flag(body, "remove_exclude")
    with st.tx(bump=True) as con:
        cols = [r[1] for r in con.execute("PRAGMA table_info(host_ledger)")]
        for ip in ips:
            a = st.one("SELECT * FROM archived_offline_hosts WHERE scope='ledger' AND ip=?", (ip,))
            if not a or st.scalar("SELECT 1 FROM host_ledger WHERE ip=?", (ip,)):
                raise UserError("归档不存在或台账已有同 IP 主机，请核对")
            row = json.loads(a["raw_json"])
            if row.get("ip") != ip:
                # 旧版 Excel 归档没有完整快照，保留原始字段备查。
                row = dict(ip=ip, grp=a["grp"], status=row.get("原状态") or "下线",
                           offline_reason=a["reason"], remark=a["raw_json"], off_total=0, off_streak=0)
            con.execute("INSERT INTO host_ledger(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))),
                        [row.get(k) for k in cols])
            aliases = row.get("aliases", [ip])
            if isinstance(aliases, str):
                try:
                    aliases = json.loads(aliases)
                except ValueError:
                    raise UserError("归档中的关联地址损坏，未恢复")
            if not isinstance(aliases, list) or not all(isinstance(x, str) for x in aliases):
                raise UserError("归档中的关联地址格式错误，未恢复")
            con.executemany("INSERT OR IGNORE INTO host_ips VALUES(?,?)", [(ip, x) for x in aliases])
            con.execute("DELETE FROM archived_offline_hosts WHERE scope='ledger' AND ip=?", (ip,))
            if remove:
                con.execute("DELETE FROM excluded_ips WHERE ip=?", (ip,))
    return dict(ok=True, count=len(ips))


def classify(reason):
    s = "".join(reason.upper().split())
    if "防火墙" in s or "CMDB" in s:
        return CATEGORIES[0], "待开通CMDB"
    if "漏扫" in s and "关机" in s:
        return CATEGORIES[2], "漏扫机正常关机"
    for idx, words in [(5, ("更换IP", "已下线", "待下线")), (2, ("关机",)),
                       (1, ("业务自行安装", "自己安装", "未装")),
                       (3, ("磁盘", "网络", "未上线", "RDP", "AGENT", "脚本")), (4, ("确认", "待核"))]:
        for word in words:
            if word in s:
                return CATEGORIES[idx], word
    return CATEGORIES[-1], text(reason)[:30]


def normalize(st, body):
    dry = flag(body, "dry_run")
    rows = []
    with st.lock:
        revision = st.meta("revision")
        if not dry and body.get("revision", revision) != revision:
            raise UserError("记录已变化，请重新预览")
        for r in st.rows("SELECT * FROM host_ledger WHERE offline_reason IS NOT NULL"):
            old = r["offline_reason"]
            if text(r["offline_category"]) or not text(old):
                continue
            category, short = classify(old)
            remark = r["remark"] or ""
            if old != short and old not in remark:
                remark = (remark + "\n" if remark else "") + old
            rows.append(dict(ip=r["ip"], before=old, offline_category=category,
                             offline_reason=short, remark=remark or r["remark"]))
        backup = None
        if rows and not dry:
            backup = st.backup("整理离线原因前")
            with st.tx(bump=True) as con:
                con.executemany("""UPDATE host_ledger SET offline_category=:offline_category,
                    offline_reason=:offline_reason,remark=:remark WHERE ip=:ip""", rows)
    return dict(count=len(rows), summary=Counter(r["offline_category"] for r in rows),
                preview=rows, revision=revision, backup=backup, dry_run=dry)


def delete_cloud(st, body):
    ips = selection(body)
    with st.tx(bump=True) as con:
        for ip in ips:
            if not con.execute("DELETE FROM cloud_anomalies WHERE ip=?", (ip,)).rowcount:
                raise UserError("异常记录不存在")
    return dict(ok=True, count=len(ips))


def reasons(st):
    values = st.rows("""SELECT offline_reason AS reason FROM host_ledger
                        UNION ALL SELECT reason FROM cloud_anomalies""")
    freq = Counter(text(r["reason"]) for r in values if text(r["reason"]))
    return dict(categories=CATEGORIES, reasons=[k for k, _ in freq.most_common(50)])

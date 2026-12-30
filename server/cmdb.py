"""CMDB 全量资产：解析、Diff、增量更新。表头按特征识别，原行完整存 raw_json。"""
import collections
import json
import re

from .common import UserError, ips, none, now, text
from .xlsx_io import read_csv, read_workbook, table

CLOUD = "云上服务器"
RETIRED = "下线物理机"
ONPREM = ("云下服务器", "开发测试利用服务器", "香港物理服务器")
TYPES = (CLOUD, "云下服务器", "外网&内网&OA终端信息", "专线地址", "安全设备", "存储设备", "网络设备", RETIRED,
         "开发测试利用服务器", "香港物理服务器")
SUMMARY = "主目录"
PENDING = "待确认下线"

FIELDS = {  # 依次取第一个非空值
    "zone": ("业务区域", "网络区域"),
    "site_or_cloud": ("所属区域", "纳管平台区域", "数据中心", "本端机房"),
    "business_name": ("业务名称", "专线业务名称"),
    "app_owner": ("应用负责人", "（应用）负责人", "(应用)负责人", "主机负责人", "负责人", "责任人", "申请/使用人", "运维负责人"),
    "dept": ("部门名称", "部门1", "部门", "部门名称_2", "部门2"),
    "priority": ("优先级",),
    "os_version": ("操作系统", "操作系统版本", "系统版本"),
    "device_type": ("设备类型", "设备子类型", "人员类别"),
    "reboot_window": ("服务器重启时间", "重启时间窗口"),
}
NAME_HEADS = ("虚拟机名称", "设备名称", "终端名称", "专线业务名称")
COLS = ("name", "primary_ip", "oob_ip", "all_ips", "zone", "site_or_cloud", "business_name", "app_owner", "dev_owner", "dept",
        "priority", "os_version", "device_type", "asset_status", "status_raw", "reboot_window", "raw_json", "row_order")


def ip_role(head):
    if not ("地址" in head or re.search(r"(?<![A-Za-z])IP(?![A-Za-z])", head, re.I)):
        return None
    if re.search("互联|对端|本端", head):
        return "其他"
    return "业务" if "业务" in head or head.upper() in ("IP", "IP地址") else "带外"


def norm_status(kind, d):
    if kind == RETIRED:
        return "下线", none(d.get("主机安全纳管"))
    explicit = "资产在线情况" in d
    raw = text(d.get("资产在线情况") if explicit else d.get("主机安全纳管"))
    if re.search("下线|无资产|报废", raw):
        st = "下线"
    elif re.search("离线|关机", raw):
        st = "离线"
    elif "在线" in raw or not explicit:
        st = "在线"  # 没有在线情况列的表，未注明下线/离线即视为在线
    else:
        st = "未知"
    return st, raw or None


def build(kind, d, order):
    found = collections.OrderedDict()
    for role in ("业务", "带外", "其他"):
        for h, v in d.items():
            if ip_role(h) == role:
                for ip in ips(v):
                    found.setdefault(ip, role)
    first = lambda role: next((i for i, r in found.items() if r == role), None)
    a = {k: next((none(d.get(h)) for h in heads if none(d.get(h))), None) for k, heads in FIELDS.items()}
    a["name"] = next((none(d.get(h)) for h in NAME_HEADS if none(d.get(h))), None)
    a["dev_owner"] = none(d.get("开发负责人")) or (none(d.get("主机负责人")) if none(d.get("应用负责人")) else None)
    a["primary_ip"] = first("业务") or first("带外") or first("其他")
    a["oob_ip"] = first("带外")
    a["all_ips"] = json.dumps(list(found), ensure_ascii=False)
    a["asset_status"], a["status_raw"] = norm_status(kind, d)
    a["raw_json"] = json.dumps({k: (v if isinstance(v, (int, float)) else text(v)) for k, v in d.items() if v is not None}, ensure_ascii=False)
    a["row_order"] = order
    a["_ips"] = found
    return a


def identify(store, name, heads, filename):
    clean = re.sub(r"\s+", "", name)
    if clean in TYPES:
        return clean
    for t in TYPES:
        if t in clean or t in filename:
            return t
    h, best = set(heads), []
    for t in TYPES:
        old = set(json.loads(store.meta("cmdb_heads:" + t, "[]")))
        if old and len(h & old) / len(h | old) >= 0.8:
            best.append((len(h & old) / len(h | old), t))
    best.sort(reverse=True)
    return best[0][1] if best and (len(best) == 1 or best[0][0] > best[1][0]) else None


def load(store, files):
    out = {"types": {}, "heads": {}, "summary": None, "ignored": [], "files": []}
    for fn, data in files:
        book = read_csv(data) if fn.lower().endswith(".csv") else read_workbook(data)
        out["files"].append(fn)
        for sheet, rows in book.items():
            if sheet.strip() == SUMMARY:
                out["summary"] = rows
                continue
            heads, body = table(rows)
            t = identify(store, sheet, heads, fn) if body else None
            if not t:
                out["ignored"].append(sheet)
            elif t in out["types"]:
                raise UserError("「%s」出现了两次，请只保留一份" % t)
            else:
                out["types"][t], out["heads"][t] = body, heads
    if not out["types"]:
        raise UserError("没有识别到 CMDB 资产表，请确认工作表名称或表头")
    return out


def _pair(new, old):
    """把新行与库内资产配对：名称+IP → 主IP → 名称，后两级要求双方都唯一。"""
    pairs, new, old = [], list(new), list(old)
    levels = ((lambda a: (a["name"], a["_set"]), False), (lambda a: (a["name"], a["primary_ip"]) if a["primary_ip"] else None, True),
              (lambda a: a["primary_ip"], True), (lambda a: a["name"], True))
    for key, unique in levels:
        idx = collections.defaultdict(list)
        for o in old:
            if key(o) is not None:
                idx[key(o)].append(o)
        cnt = collections.Counter(key(n) for n in new)
        rest, used = [], set()
        for n in new:
            c = [o for o in idx.get(key(n), []) if o["id"] not in used] if key(n) is not None else []
            if c and (not unique or (len(idx[key(n)]) == 1 and cnt[key(n)] == 1)):
                same = next((o for o in c if o["raw_json"] == n["raw_json"]), c[0])
                used.add(same["id"])
                pairs.append((n, same))
            else:
                rest.append(n)
        new, old = rest, [o for o in old if o["id"] not in used]
    return pairs, new, old


def compute(store, loaded):
    plan = {"types": {}, "loaded": loaded}
    for t, body in loaded["types"].items():
        new = []
        for i, d in enumerate(body):
            a = build(t, d, i)
            a["_set"] = tuple(sorted(a["_ips"]))
            new.append(a)
        old = store.rows("SELECT * FROM cmdb_assets WHERE asset_type=?", (t,))
        for o in old:
            o["_set"] = tuple(sorted(json.loads(o["all_ips"] or "[]")))
        pairs, add, gone = _pair(new, old)
        changed, back, touched = [], [], []
        for n, o in pairs:
            a, b = json.loads(o["raw_json"]), json.loads(n["raw_json"])
            diff = [(k, text(a.get(k)), text(b.get(k))) for k in dict.fromkeys(list(a) + list(b)) if text(a.get(k)) != text(b.get(k))]
            if o["missing_since"]:
                back.append((n, o))
            if diff:
                changed.append((n, o, diff))
            touched.append((n, o))
        missing = [o for o in gone if o["asset_status"] == "在线"]
        quiet = [o for o in gone if o["asset_status"] != "在线" and not o["missing_since"]]
        nm, ip = {o["name"] for o in missing if o["name"]}, {o["primary_ip"] for o in missing if o["primary_ip"]}
        unsure = [a for a in add if a["name"] in nm or a["primary_ip"] in ip]
        plan["types"][t] = {"total": len(new), "add": add, "changed": changed, "missing": missing, "quiet": quiet, "back": back,
                            "touched": touched, "unsure": unsure}
    return plan


def preview(plan, limit=100):
    out = []
    for t, p in plan["types"].items():
        brief = lambda a: {"name": a["name"], "ip": a["primary_ip"], "business": a["business_name"]}
        out.append({"type": t, "total": p["total"], "added": len(p["add"]), "changed": len(p["changed"]), "missing": len(p["missing"]),
                    "unsure": len(p["unsure"]), "add_list": [brief(a) for a in p["add"][:limit]],
                    "missing_list": [brief(a) for a in p["missing"][:limit]],
                    "change_list": [dict(brief(n), diff=[{"field": f, "old": a, "new": b} for f, a, b in d]) for n, _, d in p["changed"][:limit]]})
    return {"types": out, "ignored": plan["loaded"]["ignored"], "added": sum(x["added"] for x in out),
            "changed": sum(x["changed"] for x in out), "missing": sum(x["missing"] for x in out), "unsure": sum(x["unsure"] for x in out)}


def apply(con, plan, batch, initial=False):
    stamp = now()
    logs = []

    def link(aid, a):
        con.execute("DELETE FROM cmdb_asset_ips WHERE asset_id=?", (aid,))
        con.executemany("INSERT INTO cmdb_asset_ips VALUES(?,?,?)", [(aid, i, r) for i, r in a["_ips"].items()])

    for t, p in plan["types"].items():
        for n, o in p["touched"]:
            con.execute("UPDATE cmdb_assets SET %s,missing_since=NULL,updated_at=? WHERE id=?" % ",".join(c + "=?" for c in COLS),
                        [n[c] for c in COLS] + [stamp, o["id"]])
            link(o["id"], n)
        for n, o, diff in p["changed"]:
            logs += [(batch, o["id"], t, n["name"], n["primary_ip"], "变更", f, a, b, stamp) for f, a, b in diff]
        for n, o in p["back"]:
            logs.append((batch, o["id"], t, n["name"], n["primary_ip"], "恢复", "状态", o["asset_status"], n["asset_status"], stamp))
        keys = {r[0] for r in con.execute("SELECT asset_key FROM cmdb_assets WHERE asset_type=?", (t,))}
        for a in p["add"]:
            base = key = "%s|%s" % (a["name"] or "", a["primary_ip"] or "")
            i = 2
            while key in keys:
                key, i = "%s#%d" % (base, i), i + 1
            keys.add(key)
            cur = con.execute("INSERT INTO cmdb_assets(asset_type,asset_key,updated_at,%s) VALUES(%s)" % (",".join(COLS), ",".join("?" * (len(COLS) + 3))),
                              [t, key, stamp] + [a[c] for c in COLS])
            link(cur.lastrowid, a)
            if not initial:
                logs.append((batch, cur.lastrowid, t, a["name"], a["primary_ip"], "新增", None, None, None, stamp))
        for o in p["missing"]:
            con.execute("UPDATE cmdb_assets SET asset_status=?,missing_since=? WHERE id=?", (PENDING, stamp[:10], o["id"]))
            logs.append((batch, o["id"], t, o["name"], o["primary_ip"], PENDING, "状态", o["asset_status"], PENDING, stamp))
        for o in p["quiet"]:
            con.execute("UPDATE cmdb_assets SET missing_since=? WHERE id=?", (stamp[:10], o["id"]))
        con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("cmdb_heads:" + t, json.dumps(plan["loaded"]["heads"][t], ensure_ascii=False)))
    con.executemany("INSERT INTO cmdb_change_log(batch_id,asset_id,asset_type,name,ip,action,field,old_value,new_value,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)", logs)
    if plan["loaded"]["summary"]:
        con.execute("DELETE FROM cmdb_summary")
        con.executemany("INSERT INTO cmdb_summary VALUES(?,?)", [(i, json.dumps(r, ensure_ascii=False)) for i, r in enumerate(plan["loaded"]["summary"])])

"""CMDB × 主机安全联动：盲区、未入库主机、状态矛盾、单机档案。"""
import collections
import json
import re

from . import cmdb
from .common import ip_sort, linkable
from .weekly import excluded

SERVER_TYPE = re.compile("物理机|虚拟机|服务器|主机")


def _index(rows, own):
    """ip -> 对象。主 IP 必收；其余 IP 只在唯一归属时才收，避免容器网段等共用地址误配。"""
    out, count = {}, collections.Counter(r["ip"] for r in rows)
    obj = own
    for r in rows:
        if count[r["ip"]] == 1 and linkable(r["ip"]) and r["key"] in obj:
            out[r["ip"]] = obj[r["key"]]
    for o in obj.values():
        out[o["ip"]] = o
    return out


def host_index(store):
    own = {r["ip"]: r for r in store.rows("SELECT * FROM host_ledger WHERE status!='下线'")}
    return _index(store.rows("SELECT ip AS key,host_ip AS ip FROM host_ips"), own)


def cloud_index(store):
    own = {r["instance_id"]: r for r in store.rows("SELECT * FROM cloud_instances")}
    return _index(store.rows("SELECT instance_id AS key,ip FROM cloud_instance_ips"), own)


def assets(store, types):
    out = store.rows("SELECT * FROM cmdb_assets WHERE asset_type IN(%s) ORDER BY asset_type,row_order" % ",".join("?" * len(types)), types)
    for a in out:
        a["_ips"] = json.loads(a["all_ips"] or "[]")
    return out


def _row(a, **kw):
    r = {k: a[k] for k in ("id", "asset_type", "name", "zone", "site_or_cloud", "business_name", "app_owner", "dev_owner", "dept", "priority", "status_raw")}
    r["ip"] = a["primary_ip"]
    r.update(kw)
    return r


def blind_onprem(store):
    managed, skip, out = host_index(store), excluded(store), []
    for a in assets(store, cmdb.ONPREM):
        if a["asset_status"] != "在线" or "重复" in (a["status_raw"] or "") or not a["_ips"]:
            continue
        if a["device_type"] and not SERVER_TYPE.search(a["device_type"]):
            continue
        if any(i in skip or i in managed for i in a["_ips"]):
            continue
        out.append(_row(a, finding="未纳管"))
    return out


def blind_cloud(store):
    if not store.scalar("SELECT COUNT(*) FROM cloud_instances"):
        return []
    inst, skip, out = cloud_index(store), excluded(store), []
    for a in assets(store, (cmdb.CLOUD,)):
        if a["asset_status"] != "在线" or not a["_ips"] or any(i in skip for i in a["_ips"]):
            continue
        hit = [inst[i] for i in a["_ips"] if i in inst]
        if any(h["state"] == "在线" for h in hit):
            continue
        out.append(_row(a, finding="安骑士未见" if not hit else "实例已关机" if hit[0]["state"] == "关机" else "安骑士离线"))
    return out


def shadow(store):
    known = {r["ip"] for r in store.rows("SELECT DISTINCT ip FROM cmdb_asset_ips")}
    own = collections.defaultdict(set)
    for ip, h in host_index(store).items():
        own[h["ip"]].add(ip)
    out = []
    for r in store.rows("SELECT * FROM host_ledger WHERE status!='下线'"):
        if not own[r["ip"]] & known:
            out.append({"id": r["ip"], "ip": r["ip"], "name": r["hostname"], "source": "云下 · " + (r["platform"] or ""), "grp": r["grp"], "os": r["os"],
                        "state": r["status"], "last_online": r["last_online"]})
    own = collections.defaultdict(set)
    for ip, i in cloud_index(store).items():
        own[i["instance_id"]].add(ip)
    for i in store.rows("SELECT * FROM cloud_instances"):
        if not own[i["instance_id"]] & known:
            out.append({"id": i["instance_id"], "ip": i["ip"], "name": i["name"], "source": "云上 · 安骑士", "grp": i["vpc"], "os": i["os"],
                        "state": i["state"], "last_online": None})
    return sorted(out, key=lambda r: (r["source"][:2], ip_sort(r["ip"])))


def mismatch(store):
    """CMDB 写的状态与实际导出不一致。"""
    managed, inst, out = host_index(store), cloud_index(store), []
    for a in assets(store, cmdb.ONPREM + (cmdb.CLOUD,)):
        raw = a["status_raw"] or ""
        if a["asset_type"] == cmdb.CLOUD:
            if a["asset_status"] in ("离线", "下线") and any(i in inst and inst[i]["state"] == "在线" for i in a["_ips"]):
                out.append(_row(a, finding="CMDB 写%s，安骑士在线" % a["asset_status"]))
            continue
        hit = any(i in managed for i in a["_ips"])
        if "未纳管" in raw and hit:
            out.append(_row(a, finding="CMDB 写未纳管，实际已纳管"))
        elif raw == "在线" and a["_ips"] and not hit:
            out.append(_row(a, finding="CMDB 写在线，导出里没有"))
    return out


def profile(store, ip):
    host = host_index(store).get(ip) or store.one("SELECT * FROM host_ledger WHERE ip=?", (ip,))
    inst = cloud_index(store).get(ip)
    keys = list(dict.fromkeys([ip] + ([host["ip"]] if host else []) + ([inst["ip"]] if inst else [])))
    q = ",".join("?" * len(keys))
    found = store.rows("SELECT DISTINCT a.* FROM cmdb_assets a JOIN cmdb_asset_ips i ON i.asset_id=a.id WHERE i.ip IN(%s)" % q, keys)
    for a in found:
        a["raw"] = json.loads(a.pop("raw_json"))
        a["changes"] = store.rows("SELECT action,field,old_value,new_value,created_at FROM cmdb_change_log WHERE asset_id=? ORDER BY id DESC LIMIT 20", (a["id"],))
    if inst:
        inst = {k: v for k, v in inst.items() if k != "raw_json"}
    from . import migration
    return {"ip": ip, "assets": found, "host": host, "cloud": inst,
            "traces": store.rows("SELECT * FROM offline_traces WHERE ip IN(%s) ORDER BY check_date DESC LIMIT 60" % q, keys),
            "migration": next((r for r in migration.detail(store) if r["ip"] in keys), None),
            "anomaly": store.one("SELECT * FROM cloud_anomalies WHERE ip IN(%s)" % q, keys),
            "archived": store.rows("SELECT scope,archived_date,reason FROM archived_offline_hosts WHERE ip IN(%s)" % q, keys),
            "excluded": store.one("SELECT * FROM excluded_ips WHERE ip IN(%s)" % q, keys)}

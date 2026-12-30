"""通用小工具：文本、日期、IP。"""
import datetime as dt
import ipaddress
import re


class UserError(Exception):
    """可直接展示给用户的错误。"""


_OCT = r"\d{1,3}(?:\.\d{1,3}){3}"
IP_RE = re.compile(r"(?<![\d.])" + _OCT + r"(?!\d|\.\d)")
_RANGE = re.compile(r"(?<![\d.])(" + _OCT + r")\s*[~～\-–]\s*(" + _OCT + r"|\d{1,3})(?![\d.])")


def text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def none(v):
    return text(v) or None


def valid_ip(s):
    try:
        return ipaddress.ip_address(s).version == 4
    except ValueError:
        return False


def ip_sort(ip):
    return tuple(int(p) for p in ip.split(".")) if ip and valid_ip(ip) else (999,)


def ips(v):
    """提取全部合法 IPv4（保序去重）；明确的短范围 a.b.c.1~5 会展开，CIDR 只取书写的地址。"""
    s = text(v)
    out = [x for x in IP_RE.findall(s) if valid_ip(x)]
    for a, b in _RANGE.findall(s):
        if not valid_ip(a):
            continue
        head, lo = a.rsplit(".", 1)
        if "." in b:
            if b.rsplit(".", 1)[0] != head:
                continue
            b = b.rsplit(".", 1)[1]
        if int(lo) < int(b) <= 255 and int(b) - int(lo) <= 64:
            out += ["%s.%d" % (head, i) for i in range(int(lo), int(b) + 1)]
    return list(dict.fromkeys(out))


def linkable(ip):
    """链路本地、回环等地址每台机器都可能有，不能用来关联。"""
    a = ipaddress.ip_address(ip)
    return not (a.is_link_local or a.is_loopback or a.is_unspecified or a.is_multicast or ip.startswith("255."))


def iso_day(v):
    """尽量取出 YYYY-MM-DD，取不出返回空串。"""
    m = re.search(r"(20\d\d)[-/.年]?(\d{1,2})[-/.月]?(\d{1,2})", text(v))
    if not m:
        return ""
    try:
        return dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return ""


def check_day(s):
    try:
        return dt.date.fromisoformat(text(s)).isoformat()
    except ValueError:
        raise UserError("检查日期格式应为 YYYY-MM-DD")


def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def to_int(v):
    try:
        return int(float(text(v)))
    except ValueError:
        return None


def to_rate(v):
    s = text(v)
    try:
        return float(s[:-1]) / 100 if s.endswith("%") else float(s)
    except ValueError:
        return None

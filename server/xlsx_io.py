"""xlsx 读写。有 openpyxl 时优先用，没有则走标准库；两套返回同样的结果。

read_workbook(bytes) -> {表名: 行列表}；纵向合并单元格已向下补值，空行已去掉，日期统一成 ISO 文本。
"""
import csv
import datetime as dt
import io
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from .common import UserError, text

try:
    import openpyxl
except ImportError:
    openpyxl = None
if os.environ.get("HOSTSEC_NO_OPENPYXL"):
    openpyxl = None

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MAX_UNZIPPED = 400 * 1024 * 1024
_EMPTY_FILL = re.compile(rb"<((?:\w+:)?)fill\s*/>|<((?:\w+:)?)fill\s*>\s*</(?:\w+:)?fill\s*>")


def open_zip(data):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise UserError("文件不是有效的 xlsx / zip，可能已损坏")
    if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
        raise UserError("压缩包解压后过大，已拒绝处理")
    return z


def fix_styles(data):
    """给空 <fill/> 补 patternFill；只补内容不删节点，样式索引不变。"""
    src, out = open_zip(data), io.BytesIO()

    def sub(m):
        p = m.group(1) or m.group(2) or b""
        return b"<" + p + b'fill><' + p + b'patternFill patternType="none"/></' + p + b"fill>"

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for i in src.infolist():
            b = src.read(i)
            dst.writestr(i.filename, _EMPTY_FILL.sub(sub, b) if i.filename == "xl/styles.xml" else b)
    return out.getvalue()


def _norm(v):
    if isinstance(v, dt.datetime):
        if v.microsecond >= 500000:
            v += dt.timedelta(seconds=1)
        v = v.replace(microsecond=0)
        return v.strftime("%Y-%m-%d") if v.time() == dt.time(0) else v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, dt.time):
        return v.strftime("%H:%M:%S")
    if isinstance(v, dt.timedelta):
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str):
        v = v.replace("\r\n", "\n")
        return v if v.strip() else None
    return v


def _finish(grid, merges):
    """grid: {行号: {列号: 值}}，从 1 开始。"""
    for c1, r1, c2, r2 in merges:
        v = grid.get(r1, {}).get(c1)
        if v is not None and r2 > r1 and r2 - r1 < 5000:
            for r in range(r1 + 1, r2 + 1):
                grid.setdefault(r, {}).setdefault(c1, v)
    rows = []
    for r in sorted(grid):
        d = {c: v for c, v in grid[r].items() if v is not None}
        if d:
            rows.append([d.get(c) for c in range(1, max(d) + 1)])
    return rows


def _read_openpyxl(data):
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except TypeError:
        wb = openpyxl.load_workbook(io.BytesIO(fix_styles(data)), data_only=True)
    out = {}
    for ws in wb.worksheets:
        grid = {}
        for row in ws.iter_rows():
            for c in row:
                v = _norm(c.value)
                if v is not None:
                    grid.setdefault(c.row, {})[c.column] = v
        out[ws.title] = _finish(grid, [m.bounds for m in ws.merged_cells.ranges])
    return out


def _ref(ref):
    m = re.match(r"\$?([A-Z]+)\$?(\d+)", ref)
    n = 0
    for ch in m[1]:
        n = n * 26 + ord(ch) - 64
    return n, int(m[2])


def _string(el):
    return "".join(t.text or "" for t in el.findall(NS + "t")) + \
        "".join(t.text or "" for r in el.findall(NS + "r") for t in r.findall(NS + "t"))


def _date_styles(z):
    if "xl/styles.xml" not in z.namelist():
        return []
    root = ET.fromstring(z.read("xl/styles.xml"))
    builtin = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))
    custom = {}
    for f in root.iter(NS + "numFmt"):
        code = re.sub(r'"[^"]*"|\\.|\[(?!h+\]|m+\]|s+\])[^\]]*\]', "", f.get("formatCode") or "").split(";")[0]
        custom[int(f.get("numFmtId"))] = bool(re.search(r"[dmhysDMHYS]", code))
    xfs = root.find(NS + "cellXfs")
    ids = [int(x.get("numFmtId") or 0) for x in xfs] if xfs is not None else []
    return [custom.get(i, i in builtin) for i in ids]


def _read_stdlib(data):
    z = open_zip(data)
    names = set(z.namelist())
    if "xl/workbook.xml" not in names:
        raise UserError("不是有效的 xlsx 文件")
    shared = []
    if "xl/sharedStrings.xml" in names:
        shared = [_string(s) for s in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(NS + "si")]
    dates = _date_styles(z)
    book = ET.fromstring(z.read("xl/workbook.xml"))
    pr = book.find(NS + "workbookPr")
    epoch = dt.datetime(1904, 1, 1) if pr is not None and pr.get("date1904") in ("1", "true") else dt.datetime(1899, 12, 30)
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    out = {}
    for s in book.iter(NS + "sheet"):
        t = rels[s.get(RNS + "id")]
        t = t.lstrip("/") if t.startswith("/") else "xl/" + t
        if t not in names or "worksheets" not in t:
            continue
        root, grid, rn = ET.fromstring(z.read(t)), {}, 0
        for row in root.iter(NS + "row"):
            rn = int(row.get("r") or rn + 1)
            cn = 0
            for c in row.findall(NS + "c"):
                cn = _ref(c.get("r"))[0] if c.get("r") else cn + 1
                typ, v = c.get("t") or "n", c.find(NS + "v")
                raw = v.text if v is not None else None
                if typ == "inlineStr":
                    el = c.find(NS + "is")
                    val = _string(el) if el is not None else None
                elif raw is None:
                    continue
                elif typ == "s":
                    val = shared[int(raw)]
                elif typ == "b":
                    val = raw == "1"
                elif typ == "n":
                    val = float(raw)
                    sid = int(c.get("s") or 0)
                    if sid < len(dates) and dates[sid]:
                        d = epoch + dt.timedelta(days=val)
                        val = d.time() if 0 <= val < 1 else d
                elif typ == "d":
                    val = raw.replace("T", " ")
                else:
                    val = raw
                val = _norm(val)
                if val is not None:
                    grid.setdefault(rn, {})[cn] = val
        merges = []
        for m in root.iter(NS + "mergeCell"):
            a, b = (m.get("ref").split(":") * 2)[:2]
            merges.append(_ref(a) + _ref(b))
        out[s.get("name")] = _finish(grid, merges)
    return out


def read_workbook(data):
    if openpyxl is not None:
        open_zip(data)
        try:
            return _read_openpyxl(data)
        except UserError:
            raise
        except Exception:
            pass  # 在线表格导出的文件常有不规范之处，换标准库再读一次
    try:
        return _read_stdlib(data)
    except (ET.ParseError, KeyError, IndexError, ValueError) as e:
        raise UserError("表格无法解析：%s" % e)


def read_csv(data):
    for enc in ("utf-8-sig", "gb18030"):
        try:
            s = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise UserError("CSV 编码无法识别")
    return {"Sheet1": [[c if c.strip() else None for c in r] for r in csv.reader(io.StringIO(s)) if any(x.strip() for x in r)]}


def zip_members(data):
    """返回 [(解码后的文件名, bytes)]。未标 UTF-8 的文件名依次按 UTF-8 / GB18030 解码。"""
    z, out = open_zip(data), []
    for i in z.infolist():
        if i.is_dir():
            continue
        name = i.filename
        if not i.flag_bits & 0x800:
            try:
                raw = name.encode("cp437")
                try:
                    name = raw.decode("utf-8")
                except UnicodeDecodeError:
                    name = raw.decode("gb18030")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
        base = name.replace("\\", "/").rsplit("/", 1)[-1]
        if "__MACOSX" in name or base.startswith((".", "~$")):
            continue
        if i.flag_bits & 0x1:
            raise UserError("压缩包带密码，请先解压再拖入")
        out.append((base, z.read(i)))
    return out


def table(rows):
    """跳过单格横幅，返回 (表头, [行字典])。重名列加 _2，无名列记为 列N，保证不丢列。"""
    i = 0
    while i + 1 < len(rows) and i < 10:
        if sum(v is not None for v in rows[i]) > 1 or sum(v is not None for v in rows[i + 1]) < 2:
            break
        i += 1
    if not rows:
        return [], []
    body = rows[i + 1:]
    width = max([len(rows[i])] + [len(r) for r in body])
    heads, seen = [], {}
    for j in range(width):
        h = re.sub(r"\s+", "", text(rows[i][j])) if j < len(rows[i]) else ""
        h = h or "列%d" % (j + 1)
        seen[h] = seen.get(h, 0) + 1
        heads.append(h if seen[h] == 1 else "%s_%d" % (h, seen[h]))
    return heads, [dict(zip(heads, list(r) + [None] * (width - len(r)))) for r in body]


# ---------- 写 ----------
_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _colname(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet_name(n, used):
    n = re.sub(r"[\[\]:*?/\\]", "_", n)[:31] or "Sheet"
    base, i = n, 2
    while n in used:
        n = "%s_%d" % (base[:28], i)
        i += 1
    used.add(n)
    return n


def _widths(rows):
    w = {}
    for r in rows[:500]:
        for j, v in enumerate(r):
            size = max((sum(2 if ord(c) > 255 else 1 for c in line) for line in text(v).split("\n")), default=0)
            w[j] = max(w.get(j, 0), size)
    return [min(max(w[j] + 2, 8), 48) for j in sorted(w)]


def write_workbook(sheets, percent=("在线率", "完成率")):
    """sheets: [(表名, 行列表)]，第一行为表头。字符串一律按文本写，不会变成公式。"""
    used = set()
    sheets = [(_sheet_name(n, used), [[_BAD.sub("", v) if isinstance(v, str) else v for v in r] for r in rows]) for n, rows in sheets]
    return (_write_openpyxl if openpyxl is not None else _write_stdlib)(sheets, set(percent))


def _write_openpyxl(sheets, percent):
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets:
        ws = wb.create_sheet(name)
        head = rows[0] if rows else []
        for i, r in enumerate(rows, 1):
            for j, v in enumerate(r, 1):
                if v is None or v == "":
                    continue
                c = ws.cell(i, j)
                c.value = v
                if isinstance(v, str):
                    c.data_type = "s"
                if i == 1:
                    c.font = Font(bold=True)
                elif isinstance(v, float) and j <= len(head) and head[j - 1] in percent:
                    c.number_format = "0.0%"
        for j, w in enumerate(_widths(rows), 1):
            ws.column_dimensions[_colname(j)].width = w
        if head:
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = "A1:%s%d" % (_colname(len(head)), len(rows))
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _write_stdlib(sheets, percent):
    main = NS[1:-1]
    decl = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ct = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        n = len(sheets)
        z.writestr("[Content_Types].xml", decl + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="%ssheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="%sstyles+xml"/>' % (ct, ct) +
                   "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="%sworksheet+xml"/>' % (i + 1, ct) for i in range(n)) + "</Types>")
        z.writestr("_rels/.rels", decl + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="%s/officeDocument" Target="xl/workbook.xml"/></Relationships>' % rel)
        z.writestr("xl/workbook.xml", decl + '<workbook xmlns="%s" xmlns:r="%s"><sheets>' % (main, rel) +
                   "".join('<sheet name=%s sheetId="%d" r:id="rId%d"/>' % (quoteattr(s[0]), i + 1, i + 1) for i, s in enumerate(sheets)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", decl + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
                   "".join('<Relationship Id="rId%d" Type="%s/worksheet" Target="worksheets/sheet%d.xml"/>' % (i + 1, rel, i + 1) for i in range(n)) +
                   '<Relationship Id="rId%d" Type="%s/styles" Target="styles.xml"/></Relationships>' % (n + 1, rel))
        z.writestr("xl/styles.xml", decl + '<styleSheet xmlns="%s"><numFmts count="1"><numFmt numFmtId="164" formatCode="0.0%%"/></numFmts>'
                   '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                   '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="3">'
                   '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
                   '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
                   '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>' % main)
        for i, (_, rows) in enumerate(sheets):
            head = rows[0] if rows else []
            x = [decl, '<worksheet xmlns="%s">' % main]
            if head:
                x.append('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>')
                x.append("<cols>" + "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (j, j, w) for j, w in enumerate(_widths(rows), 1)) + "</cols>")
            x.append("<sheetData>")
            for r, row in enumerate(rows, 1):
                x.append('<row r="%d">' % r)
                for j, v in enumerate(row, 1):
                    if v is None or v == "":
                        continue
                    ref = "%s%d" % (_colname(j), r)
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        st = 2 if r > 1 and isinstance(v, float) and j <= len(head) and head[j - 1] in percent else 0
                        x.append('<c r="%s" s="%d"><v>%r</v></c>' % (ref, st, v))
                    else:
                        x.append('<c r="%s" s="%d" t="inlineStr"><is><t xml:space="preserve">%s</t></is></c>' % (ref, 1 if r == 1 else 0, escape(str(v))))
                x.append("</row>")
            x.append("</sheetData>")
            if head:
                x.append('<autoFilter ref="A1:%s%d"/>' % (_colname(len(head)), len(rows)))
            x.append("</worksheet>")
            z.writestr("xl/worksheets/sheet%d.xml" % (i + 1), "".join(x))
    return b.getvalue()

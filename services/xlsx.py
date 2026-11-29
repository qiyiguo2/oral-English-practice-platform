"""最小化的 XLSX 生成器（只依赖标准库）。

项目原本只有 Flask 一个第三方依赖，为了一张作业成绩表再装 openpyxl（及其
et_xmlfile 依赖）不划算：这里只需要「多个 sheet、文本/数字单元格、几行加粗、
列宽」这几件事，直接按 OOXML 拼出 zip 就够了。生成的文件在 Excel、WPS 和
LibreOffice 里都能正常打开。

只支持本模块用到的子集：
- 一个工作簿里多个 sheet，sheet 名自动去掉 Excel 不允许的字符并去重；
- 单元格按 Python 类型自动区分文本/数字，None 写成空单元格；
- 行可以整行加粗（表头、合计行）；
- 可选的列宽。
"""
import datetime
import re
import zipfile
from io import BytesIO
from xml.sax.saxutils import escape

# Excel 的 sheet 名限制：1~31 个字符，且不能包含这些字符
SHEET_BAD_CHARS = re.compile(r"[\[\]:*?/\\]")

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
  %s
</Types>"""

ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

WORKBOOK_HEAD = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>%s</sheets>
</workbook>"""

WORKBOOK_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  %s
  <Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2">
    <font><sz val="11"/><name val="Calibri"/></font>
    <font><b/><sz val="11"/><name val="Calibri"/></font>
  </fonts>
  <fills count="2">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
  </fills>
  <borders count="1">
    <border><left/><right/><top/><bottom/><diagonal/></border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="2">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
  </cellXfs>
</styleSheet>"""

SHEET_HEAD = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  %s
  <sheetData>%s</sheetData>
</worksheet>"""


def _text(value):
    """XML 文本：去掉控制字符（Excel 不收），转义 & < >。"""
    raw = str(value)
    raw = "".join(ch for ch in raw if ch in "\t\n\r" or ord(ch) >= 0x20)
    return escape(raw)


def _sheet_name(name, used):
    base = SHEET_BAD_CHARS.sub("_", str(name or "Sheet")).strip() or "Sheet"
    base = base[:31]
    candidate, index = base, 2
    while candidate.lower() in used:
        suffix = "(%d)" % index
        candidate = base[:31 - len(suffix)] + suffix
        index += 1
    used.add(candidate.lower())
    return candidate


def _column(index):
    """0 → A，25 → Z，26 → AA。"""
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def _cell(value, ref, bold):
    style = ' s="1"' if bold and value not in (None, "") else ""
    if value is None or value == "":
        return '<c r="%s"%s/>' % (ref, style)
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float):
            # 去掉 0.30000000000000004 这种尾巴；NaN / inf 不是合法的 xlsx 数字
            if value != value or value in (float("inf"), float("-inf")):
                return '<c r="%s"%s/>' % (ref, style)
            value = round(value, 4)
        return '<c r="%s"%s><v>%s</v></c>' % (ref, style, value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        value = value.isoformat(sep=" ") if isinstance(value, datetime.datetime) else value.isoformat()
    return '<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (
        ref, style, _text(value))


def build(sheets):
    """把 sheet 列表拼成 xlsx 字节。

    sheets: [{"name": "班级名", "rows": [[值, ...], ...],
              "bold_rows": {0, 4}, "widths": [12, 18, ...]}]
    行的下标从 0 开始；bold_rows 里的行整行加粗。
    """
    if not sheets:
        raise ValueError("工作簿至少要有一个 sheet")

    used = set()
    names = [_sheet_name(sheet.get("name"), used) for sheet in sheets]
    overrides = "\n  ".join(
        '<Override PartName="/xl/worksheets/sheet%d.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        % (index + 1) for index in range(len(sheets)))
    workbook_sheets = "".join(
        '<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (_text(name), index + 1, index + 1)
        for index, name in enumerate(names))
    workbook_rels = "\n  ".join(
        '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (index + 1, index + 1)
        for index in range(len(sheets)))

    output = BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES % overrides)
        archive.writestr("_rels/.rels", ROOT_RELS)
        archive.writestr("xl/workbook.xml", WORKBOOK_HEAD % workbook_sheets)
        archive.writestr("xl/_rels/workbook.xml.rels", WORKBOOK_RELS % workbook_rels)
        archive.writestr("xl/styles.xml", STYLES)
        for index, sheet in enumerate(sheets):
            bold_rows = set(sheet.get("bold_rows") or ())
            widths = sheet.get("widths") or []
            cols = ""
            if widths:
                cols = "<cols>%s</cols>" % "".join(
                    '<col min="%d" max="%d" width="%s" customWidth="1"/>'
                    % (position + 1, position + 1, width)
                    for position, width in enumerate(widths))
            rows_xml = []
            for row_index, row in enumerate(sheet.get("rows") or []):
                bold = row_index in bold_rows
                cells = "".join(
                    _cell(value, "%s%d" % (_column(col_index), row_index + 1), bold)
                    for col_index, value in enumerate(row))
                rows_xml.append('<row r="%d">%s</row>' % (row_index + 1, cells))
            archive.writestr(
                "xl/worksheets/sheet%d.xml" % (index + 1),
                SHEET_HEAD % (cols, "".join(rows_xml)))
    return output.getvalue()

"""零依赖 xlsx 导出。

部署环境常常没装 openpyxl，而 Excel 导出是刚需。这里用标准库 zipfile
按 OOXML 最小结构直接写出 xlsx（内联字符串 + 数值单元格），Excel、
WPS、LibreOffice 均可正常打开。

若运行环境装有 openpyxl，则优先走 openpyxl（支持更多样式）。
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Iterable
from xml.sax.saxutils import escape

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean(s: str) -> str:
    return _ILLEGAL_XML.sub("", s)


def _col_letter(idx: int) -> str:
    """0 → A, 25 → Z, 26 → AA"""
    s = ""
    idx += 1
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def _cell_xml(ref: str, value, style: int = 0) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value != value:  # NaN
        return f'<c r="{ref}" s="{style}"/>'
    if isinstance(value, bool):
        return f'<c r="{ref}" s="{style}" t="b"><v>{1 if value else 0}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
    text = escape(_clean(str(value)))
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def write_xlsx(rows: list[list], sheet_name: str = "Sheet1",
               col_widths: list[int] | None = None) -> bytes:
    """把二维表格写成 xlsx 字节流。第一行按表头加粗。"""
    sheet_name = re.sub(r"[\[\]:*?/\\]", "_", str(sheet_name))[:31] or "Sheet1"
    if not rows:
        rows = [["（无数据）"]]
    n_cols = max(len(r) for r in rows)

    # ---- 样式：0 普通，1 表头（加粗+底色+边框），2 文本自动换行 ----
    styles = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<fonts count="2"><font><sz val="11"/><name val="等线"/></font>
<font><b/><sz val="11"/><name val="等线"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFEFF3FA"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>
<border><left style="thin"><color rgb="FFBFCDE0"/></left><right style="thin"><color rgb="FFBFCDE0"/></right>
<top style="thin"><color rgb="FFBFCDE0"/></top><bottom style="thin"><color rgb="FFBFCDE0"/></bottom><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="3">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
<alignment vertical="center" wrapText="1"/></xf>
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">
<alignment vertical="top" wrapText="1"/></xf>
</cellXfs>
<cellStyles count="1"><cellStyle name="常规" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""

    rows_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx in range(n_cols):
            val = row[c_idx] if c_idx < len(row) else None
            style = 1 if r_idx == 1 else 2
            cells.append(_cell_xml(f"{_col_letter(c_idx)}{r_idx}", val, style))
        height = ' ht="28" customHeight="1"' if r_idx == 1 else ""
        rows_xml.append(f'<row r="{r_idx}"{height}>' + "".join(cells) + "</row>")

    if col_widths is None:
        col_widths = []
        for c_idx in range(n_cols):
            best = 8
            for row in rows[:400]:
                if c_idx < len(row) and row[c_idx] is not None:
                    t = str(row[c_idx])
                    # 中文按 2 个字符宽度估算
                    w = sum(2 if ord(ch) > 127 else 1 for ch in t[:60]) + 2
                    best = max(best, min(w, 60))
            col_widths.append(best)
    cols_xml = "".join(
        f'<col min="{i+1}" max="{i+1}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(col_widths)
    )

    sheet = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
<dimension ref="A1:{_col_letter(n_cols-1)}{len(rows)}"/>
<sheetViews><sheetView workbookViewId="0" tabSelected="1">
<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>
</sheetView></sheetViews>
<sheetFormatPr defaultRowHeight="16"/>
<cols>{cols_xml}</cols>
<sheetData>{''.join(rows_xml)}</sheetData>
<autoFilter ref="A1:{_col_letter(n_cols-1)}{len(rows)}"/>
</worksheet>"""

    workbook = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""

    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>"""

    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

    wb_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/styles.xml", styles)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def dataframe_to_xlsx(df, sheet_name: str = "结果") -> bytes:
    """把 pandas DataFrame 转成 xlsx 字节流。

    优先用 openpyxl（样式更完整）；缺失时自动回落到内置写出器。
    """
    cols = [str(c) for c in df.columns]
    rows = [cols]
    for rec in df.itertuples(index=False, name=None):
        rows.append([None if v is None or v != v else v for v in rec])
    try:
        import openpyxl  # noqa: F401
        buf = io.BytesIO()
        with __import__("pandas").ExcelWriter(buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name=sheet_name[:31])
        buf.seek(0)
        return buf.getvalue()
    except Exception:
        return write_xlsx(rows, sheet_name)


def multi_sheet_xlsx(sheets: dict[str, "object"]) -> bytes:
    """多工作表导出。键为表名、值为 DataFrame。"""
    try:
        import openpyxl  # noqa: F401
        import pandas as pd
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            for name, df in sheets.items():
                df.to_excel(writer, index=False, sheet_name=str(name)[:31])
        buf.seek(0)
        return buf.getvalue()
    except Exception:
        # 内置写出器只支持单表：把多表用空行拼接，并在首列前加来源标记
        rows: list[list] = []
        for name, df in sheets.items():
            rows.append([f"### {name}"])
            rows.append([str(c) for c in df.columns])
            for rec in df.itertuples(index=False, name=None):
                rows.append([None if v is None or v != v else v for v in rec])
            rows.append([])
        return write_xlsx(rows, list(sheets.keys())[0] if sheets else "结果")
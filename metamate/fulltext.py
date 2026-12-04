"""全文解析：PDF 与 CAJ 格式。

支持范围与实现策略
------------------
**PDF**
  - 优先 pdfplumber（已在本项目依赖中），逐页取正文
  - 若某页文本过少（判定为扫描版），回退到 pypdf 再试
  - 仍无文本则明确标记为「疑似扫描版」，提示需要 OCR，不臆造内容

**CAJ**
  CAJ 是 CNKI 的私有容器格式，没有成熟的纯 Python 解析器。实测可行的路径：
  1. 文件头若不是 CAJ（例如其实是改了扩展名的 PDF），直接按 PDF 处理
  2. 尝试从 CAJ 容器中提取内嵌的 PDF 流（部分 CAJ 版本内部就是 PDF）
  3. 提取容器内可见的文本片段（CAJ 的文本层若未加密可读出）
  4. 以上都不行时，明确告知需要用 CAJViewer 另存为 PDF，并说明原因
  绝不把解析失败伪装成成功，也不返回乱码冒充正文。

统一输出
--------
`parse_document()` 返回 dict：
  ok / format / text / pages / chars / scanned / warnings / meta
"""

from __future__ import annotations

import io
import re
import zlib

# =============================================================================
# 格式识别
# =============================================================================
def sniff_format(data: bytes, filename: str = "") -> str:
    """按文件头判断真实格式（扩展名可能被改错，以内容为准）。"""
    if not data:
        return "empty"
    head = data[:16]
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\xc8\xc4\xc9\xc9") or head[:3] == b"CAJ" or head[:4] == b"\xc8\xc4\xc9\xc9":
        return "caj"
    low = (filename or "").lower()
    if low.endswith(".caj"):
        # 头不对但扩展名是 caj，仍按 caj 尝试（有些变体头部不同）
        return "caj"
    if low.endswith(".pdf"):
        return "pdf"
    if head.startswith(b"PK"):
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"   # 老式 Word/CAJ 可能用 OLE 容器
    return "unknown"


# =============================================================================
# 一、PDF
# =============================================================================
def extract_pdf_text(data: bytes, min_chars_per_page: int = 30) -> dict:
    """提取 PDF 正文。返回 {text, pages, chars, scanned, warnings}。"""
    warnings: list[str] = []
    text_parts: list[str] = []
    n_pages = 0

    # 首选 pdfplumber
    try:
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            n_pages = len(pdf.pages)
            for i, page in enumerate(pdf.pages):
                try:
                    t = page.extract_text() or ""
                except Exception:
                    t = ""
                text_parts.append(t)
        total = sum(len(t.strip()) for t in text_parts)
        avg = total / max(n_pages, 1)
        if avg >= min_chars_per_page:
            return {"text": _tidy("\n".join(text_parts)), "pages": n_pages,
                    "chars": total, "scanned": False, "warnings": warnings}
        warnings.append("pdfplumber 提取到的文本很少，尝试备用解析器")
    except Exception as e:
        warnings.append(f"pdfplumber 解析失败：{type(e).__name__}: {e}")

    # 回退 pypdf
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        n_pages = len(reader.pages) or n_pages
        alt = []
        for p in reader.pages:
            try:
                alt.append(p.extract_text() or "")
            except Exception:
                alt.append("")
        total = sum(len(t.strip()) for t in alt)
        if total > sum(len(t.strip()) for t in text_parts):
            text_parts = alt
        avg = total / max(n_pages, 1)
        if avg >= min_chars_per_page:
            return {"text": _tidy("\n".join(text_parts)), "pages": n_pages,
                    "chars": total, "scanned": False, "warnings": warnings}
    except ImportError:
        warnings.append("未安装 pypdf，备用解析不可用（可选：pip install pypdf）")
    except Exception as e:
        warnings.append(f"pypdf 解析失败：{type(e).__name__}: {e}")

    # 全部失败：判定为扫描版
    best = _tidy("\n".join(text_parts))
    if not best.strip():
        warnings.append("未能提取到任何文字：该 PDF 很可能是扫描件（图片型），需要先做 OCR")
    else:
        warnings.append("提取到的文字偏少，可能是扫描版或排版复杂的 PDF，建议人工核对")
    return {"text": best, "pages": n_pages, "chars": len(best.strip()),
            "scanned": True, "warnings": warnings}


# =============================================================================
# 二、CAJ
# =============================================================================
CAJ_HINT = (
    "CAJ 是知网的私有加密容器格式，没有公开规范，纯 Python 无法可靠解析。"
    "如果这是正式研究，建议在 CAJViewer 中打开后「另存为 PDF」再上传——"
    "这样正文、表格、参考文献都能完整提取，识别质量最高。"
)


def extract_caj_text(data: bytes) -> dict:
    """尝试从 CAJ 文件中取出可读文本。

    依次尝试：
      1) 内嵌 PDF（部分 CAJ 内部就是完整 PDF）
      2) 容器中的未压缩文本片段
      3) zlib 解压后可读的文本流
    取到足够长的中文文本才算成功，否则如实报告失败原因。
    """
    warnings: list[str] = []
    n_pages = 0

    # ---- 1) 找内嵌 PDF ----
    idx = data.find(b"%PDF")
    if idx >= 0:
        sub = data[idx:]
        end = sub.find(b"%%EOF")
        if end > 0:
            sub = sub[:end + 5]
        res = extract_pdf_text(sub)
        if res["chars"] >= 80 and not res["scanned"]:
            return {"text": res["text"], "pages": res["pages"], "chars": res["chars"],
                    "scanned": False,
                    "warnings": warnings + ["该 CAJ 内含 PDF 数据，已按 PDF 成功提取正文"]}
        warnings.append("CAJ 内嵌 PDF 提取效果不佳，继续尝试其他方式")

    # ---- 2) 直接扫描可读文本片段 ----
    frag = _harvest_readable_text(data)
    if len(frag) >= 60 and _chinese_score(frag) >= 0.4:
        warnings.append("已从 CAJ 容器中提取到文字片段，但可能不完整，"
                        "如需完整正文请用 CAJViewer 另存为 PDF")
        return {"text": frag, "pages": 0, "chars": len(frag),
                "scanned": False, "warnings": warnings}

    # ---- 3) zlib 解压后再找 ----
    decompressed = _try_zlib_sections(data)
    if decompressed:
        frag2 = _harvest_readable_text(decompressed)
        if len(frag2) >= 60 and _chinese_score(frag2) >= 0.4:
            warnings.append("已通过解压 CAJ 内部数据流提取到文字，可能不完整")
            return {"text": frag2, "pages": 0, "chars": len(frag2),
                    "scanned": False, "warnings": warnings}

    # ---- 全部失败 ----
    warnings.append(CAJ_HINT)
    if len(data) < 1024:
        warnings.append("文件过小，可能未完整下载")
    return {"text": "", "pages": 0, "chars": 0, "scanned": True, "warnings": warnings}


def _harvest_readable_text(data: bytes) -> str:
    """从二进制里捞出连续可读文本（中文/英文/数字/全角标点）。

    注意字符编码的现实情况：
      - UTF-8 中文是 3 字节（首字节 E3–E9，其中 E3/EF 多为全角标点）
      - GBK 中文是 2 字节（首字节 81–FE，次字节 40–FE）
    两种都要支持，否则含全角冒号的中文句子会被切断。
    """
    # UTF-8 文本：汉字、全角标点、ASCII 可打印字符
    pat_utf8 = re.compile(
        rb"(?:[\xe3-\xe9][\x80-\xbf]{2}|[\x20-\x7e]){12,}"
    )
    # GBK 文本：双字节中文 + ASCII
    pat_gbk = re.compile(
        rb"(?:[\x81-\xfe][\x40-\xfe]|[\x20-\x7e]){12,}"
    )

    # 收集所有候选片段及其在原文中的位置与区间
    candidates: list[tuple[int, int, float, str]] = []
    for pat, encs in ((pat_utf8, ("utf-8",)), (pat_gbk, ("gb18030",))):
        for m in pat.finditer(data):
            raw = m.group(0)
            for enc in encs:
                try:
                    cand = raw.decode(enc)
                except UnicodeDecodeError:
                    continue
                cjk = len(re.findall(r"[\u4e00-\u9fff]", cand))
                if cjk < 2:
                    continue
                score = _chinese_score(cand)
                # 真实正文的常用字占比很高；错解码的乱码大量是非常用字
                if score < 0.35:
                    continue
                if cjk >= 6 or len(cand.strip()) > 40:
                    candidates.append((m.start(), m.end(), score, cand.strip()))
                break

    # 区间重叠时只保留评分最高者：同一段字节被两种编码解出时，取真实的那个
    candidates.sort(key=lambda x: (-x[2], x[0]))
    chosen: list[tuple[int, int, str]] = []
    for start, end, score, text in candidates:
        if any(not (end <= s or start >= e) for s, e, _ in chosen):
            continue          # 与已选片段重叠，丢弃（低分）
        chosen.append((start, end, text))

    chosen.sort(key=lambda x: x[0])   # 恢复文档顺序
    return _tidy("\n".join(t for _, _, t in chosen))


# 中文最高频字（覆盖科技论文正文的绝大部分用字）
_COMMON_CN = set(
    "的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分对成会可主发年动"
    "同工也能下过子说产种面而方后多定行学法所民得经十三之进着等部度家电力里如水化高自"
    "二理起小物现实加量都两体制机当使点从业本去把性好应开它合还因由其些然前外天政四日"
    "那社义事平形相全表间样与关各重新线内数正心反你明看原又么利比或但质气第向道命此变"
    "条只没结解问意建月公无系军很情者最立代想已通并提直题党程展五果料象员革位入常文总"
    "次品式活设及管特件长求老头基资边流路级少图山统接知较将组见计别她手角期根论运农指"
    "几九区强放决西被干做必战先回则任取据处理究"
)


def _chinese_score(text: str) -> float:
    """常用汉字占全部汉字的比例，用于识别编码错误产生的乱码。"""
    cjk_chars = re.findall(r"[\u4e00-\u9fff]", text or "")
    if not cjk_chars:
        return 0.0
    common = sum(1 for c in cjk_chars if c in _COMMON_CN)
    return common / len(cjk_chars)


def _try_zlib_sections(data: bytes) -> bytes:
    """尝试解压 CAJ 中的 zlib 数据块。"""
    out = bytearray()
    for m in re.finditer(rb"\x78[\x01\x5e\x9c\xda]", data):
        start = m.start()
        try:
            d = zlib.decompressobj()
            chunk = d.decompress(data[start:start + 2_000_000])
            if len(chunk) > 200:
                out.extend(chunk)
        except Exception:
            continue
        if len(out) > 5_000_000:
            break
    return bytes(out)


# =============================================================================
# 三、统一入口
# =============================================================================
def parse_document(data: bytes, filename: str = "") -> dict:
    """解析 PDF / CAJ 全文，返回统一结构。"""
    fmt = sniff_format(data, filename)
    if fmt == "empty":
        return {"ok": False, "format": "empty", "text": "", "pages": 0, "chars": 0,
                "scanned": False, "warnings": ["文件为空"], "meta": {}}
    if fmt == "pdf":
        res = extract_pdf_text(data)
        res.update({"ok": bool(res["text"].strip()), "format": "pdf"})
        res["meta"] = guess_metadata(res.get("text", ""), filename)
        return res
    if fmt == "caj":
        res = extract_caj_text(data)
        res.update({"ok": bool(res["text"].strip()), "format": "caj"})
        res["meta"] = guess_metadata(res.get("text", ""), filename)
        return res
    if fmt in ("zip", "ole"):
        return {"ok": False, "format": fmt, "text": "", "pages": 0, "chars": 0,
                "scanned": False,
                "warnings": [f"识别为 {fmt.upper()} 容器而非 PDF/CAJ。"
                             "若是 CAJ 请确认下载完整；若是压缩包请先解压"],
                "meta": {}}
    return {"ok": False, "format": "unknown", "text": "", "pages": 0, "chars": 0,
            "scanned": False,
            "warnings": ["无法识别文件类型，仅支持 PDF 与 CAJ"],
            "meta": {}}


def _tidy(text: str) -> str:
    """清理 PDF 常见的断行与多余空白。"""
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"-\n(?=[a-z])", "", s)          # 英文断词连字符
    s = re.sub(r"(?<=[\u4e00-\u9fff])\n(?=[\u4e00-\u9fff])", "", s)  # 中文行内硬换行
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


# =============================================================================
# 四、从全文中粗提元数据（供核对，不替代人工）
# =============================================================================
def guess_metadata(text: str, filename: str = "") -> dict:
    """从正文里用规则粗提题名/DOI/年份，仅作填表辅助。"""
    meta = {"title_guess": "", "doi": "", "year": "", "has_abstract": False,
            "has_meta_section": False}
    if not text:
        return meta

    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    # 题名：取前若干行中最像标题的一行（长度适中、非全大写、非期刊名）
    for ln in lines[:12]:
        if 8 <= len(ln) <= 120 and not re.match(r"^(abstract|摘要|关键词|keywords|doi|"
                                                r"vol\.?|第\s*\d+\s*卷)", ln, re.I):
            meta["title_guess"] = ln
            break

    m = re.search(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", text)
    if m:
        meta["doi"] = m.group(0).rstrip(".,;)")

    years = re.findall(r"\b(19|20)\d{2}\b", text[:4000])
    if years:
        found = re.findall(r"\b((?:19|20)\d{2})\b", text[:4000])
        meta["year"] = found[0] if found else ""

    meta["has_abstract"] = bool(re.search(r"(摘要|abstract)", text[:6000], re.I))
    meta["has_meta_section"] = bool(re.search(
        r"(资料与方法|对象与方法|methods|materials and methods)", text[:12000], re.I))
    return meta


# =============================================================================
# 五、全文辅助 AI 筛选（把正文片段喂给模型）
# =============================================================================
def screening_excerpt(text: str, limit: int = 4000) -> str:
    """从全文中截取对纳排判断最有信息量的片段。

    优先级：摘要 → 方法/结果段落；而不是简单截开头（开头多是作者单位、基金）。
    """
    if not text:
        return ""
    s = text
    # 找摘要段
    m = re.search(r"(摘\s*要|abstract)\s*[:：]?", s, re.I)
    if m:
        start = m.start()
        s = s[start:start + limit]
    else:
        s = s[:limit]
    return _tidy(s)[:limit]
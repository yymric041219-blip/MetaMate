"""自主搜寻文献全文。

策略（按命中率与合法性排序）
--------------------------
1. **Unpaywall**：按 DOI 查开放获取（OA）副本，命中率最高，学术界的标准接口
2. **Europe PMC**：按 DOI/PMID 查 OA 全文，含 PMC 与预印本
3. **PMC / PMC OA**：由 PMC ID 直接取全文 XML 或 PDF
4. **arXiv / bioRxiv 等预印本**：按题名匹配
5. **Semantic Scholar**：补一层 OA PDF 链接

只在**合法开放获取**范围内取全文，不绕过任何付费墙，不模拟登录，
不抓取需要订阅授权的资源。找不到就明确告诉用户，而不是给出猜测的链接。

对**中文库（知网/万方/维普）**：这些没有公开的 OA 接口，程序会
如实说明，并提示用户从机构订阅渠道下载后用「上传全文」方式补入。

所有网络请求都带超时与失败兜底，单个来源失败不影响其他来源。
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36")

EMAIL_FALLBACK = "metamate@example.com"

# 域名策略：采用「拒绝危险目标」而非「只允许已知域名」。
# 原因：开放获取链接会指向大量不同出版社域名（nature.com、springer.com 等），
# 硬白名单会误拦合法资源；真正该防的是内网地址与云元数据服务。
_BLOCKED_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1", "169.254.169.254")


def _host_allowed(host: str) -> tuple[bool, str]:
    """判断目标主机是否可访问，返回 (允许, 原因)。"""
    if not host:
        return False, "网址缺少主机名"
    h = host.lower().strip(".")
    if h in _BLOCKED_HOSTS:
        return False, "指向本机或云元数据服务，已拒绝"
    if re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.)", h):
        return False, "指向内网地址，已拒绝"
    if h.endswith(".local") or h.endswith(".internal"):
        return False, "指向内网域名，已拒绝"
    if "." not in h:
        return False, "域名格式可疑"
    return True, ""


def _valid_email(mail: str) -> bool:
    """判断邮箱是否可能是真实地址（排除明显的占位邮箱）。"""
    m = str(mail or "").strip().lower()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", m):
        return False
    bad = ("example.com", "example.org", "test.com", "localhost", "your_email",
           "xxx.com", "abc.com", "foo.com")
    return not any(b in m for b in bad)


def _http_get(url: str, timeout: int = 25, accept: str = "*/*") -> tuple[bool, bytes, str]:
    """带安全校验与超时的 GET，返回 (成功, 内容, 说明)。"""
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
    except Exception:
        return False, b"", "网址格式错误"
    if parsed.scheme not in ("http", "https"):
        return False, b"", f"不支持的协议（{parsed.scheme}）"
    allowed, why = _host_allowed(host)
    if not allowed:
        return False, b"", why
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, resp.read(), f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        return False, b"", f"HTTP {e.code}"
    except Exception as e:
        return False, b"", f"{type(e).__name__}: {e}"


def _http_json(url: str, timeout: int = 25) -> tuple[bool, dict | list | None, str]:
    ok, raw, msg = _http_get(url, timeout=timeout, accept="application/json")
    if not ok:
        return False, None, msg
    try:
        return True, json.loads(raw.decode("utf-8", errors="replace")), msg
    except Exception as e:
        return False, None, f"JSON 解析失败：{e}"


# =============================================================================
# 一、Unpaywall（按 DOI）
# =============================================================================
def find_by_unpaywall(doi: str, email: str = "") -> dict:
    """查询某 DOI 的开放获取副本。

    注意两个坑：
      1. DOI 里的 "/" 是 DOI 本身的一部分，必须保留；整体做 URL 编码即可
      2. Unpaywall 现在校验邮箱有效性，example.com 之类的占位邮箱会返回 422
    """
    doi = str(doi or "").strip()
    if not doi:
        return {"ok": False, "source": "Unpaywall", "pdf_url": "", "landing": "",
                "is_oa": False, "note": "缺少 DOI"}
    if not _valid_email(email):
        return {"ok": False, "source": "Unpaywall", "pdf_url": "", "landing": "",
                "is_oa": False,
                "note": "需填写真实联系邮箱（Unpaywall 会校验，示例邮箱返回 422）"}
    # 只对 DOI 做安全编码，斜杠保留
    encoded = urllib.parse.quote(doi, safe="/:;()")
    url = (f"https://api.unpaywall.org/v2/{encoded}"
           f"?email={urllib.parse.quote(email)}")
    ok, data, msg = _http_json(url)
    if not ok or not isinstance(data, dict):
        note = msg
        if "422" in str(msg):
            note = "Unpaywall 拒绝请求（邮箱无效或该 DOI 未收录）"
        return {"ok": False, "source": "Unpaywall", "pdf_url": "", "landing": "",
                "is_oa": False, "note": note}

    best = data.get("best_oa_location") or {}
    pdf_url = best.get("url_for_pdf") or ""
    landing = best.get("url") or data.get("doi_url") or ""
    # 若 best 没有 PDF，遍历所有 OA 位置找第一个带 PDF 的
    if not pdf_url:
        for loc in (data.get("oa_locations") or []):
            if loc.get("url_for_pdf"):
                pdf_url = loc["url_for_pdf"]
                landing = landing or loc.get("url", "")
                break
    return {
        "ok": bool(pdf_url or landing),
        "source": "Unpaywall",
        "pdf_url": pdf_url, "landing": landing,
        "is_oa": bool(data.get("is_oa")),
        "version": best.get("version", ""),
        "license": best.get("license", ""),
        "note": "" if data.get("is_oa") else "该文献不是开放获取，需通过机构订阅获取",
    }


# =============================================================================
# 二、Europe PMC（按 DOI / PMID）
# =============================================================================
def find_by_europepmc(doi: str = "", pmid: str = "") -> dict:
    """查询 Europe PMC 的开放获取全文。"""
    q = ""
    if doi:
        q = f'DOI:"{doi}"'
    elif pmid:
        q = f"EXT_ID:{pmid}"
    if not q:
        return {"ok": False, "source": "Europe PMC", "pdf_url": "", "pmcid": "",
                "note": "缺少 DOI 或 PMID"}
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?"
           + urllib.parse.urlencode({"query": q, "format": "json",
                                     "resultType": "core", "pageSize": 3}))
    ok, data, msg = _http_json(url, timeout=35)
    if not ok or not isinstance(data, dict):
        note = msg
        if "timed out" in str(msg).lower() or "Timeout" in str(msg):
            note = "Europe PMC 响应超时（网络较慢时可重试）"
        return {"ok": False, "source": "Europe PMC", "pdf_url": "", "pmcid": "", "note": note}

    hits = ((data.get("resultList") or {}).get("result") or [])
    if not hits:
        return {"ok": False, "source": "Europe PMC", "pdf_url": "", "pmcid": "",
                "note": "Europe PMC 未收录"}
    r = hits[0]
    pmcid = r.get("pmcid") or ""
    is_oa = str(r.get("isOpenAccess", "")).upper() == "Y"
    pdf_url = ""
    if pmcid:
        pdf_url = (f"https://www.ebi.ac.uk/europepmc/webservices/rest/"
                   f"{pmcid}/fullTextPDF")
    return {"ok": bool(pdf_url) and is_oa, "source": "Europe PMC",
            "pdf_url": pdf_url if is_oa else "", "pmcid": pmcid,
            "landing": f"https://europepmc.org/article/{r.get('source','MED')}/{r.get('id','')}",
            "is_oa": is_oa,
            "note": "" if is_oa else "Europe PMC 有记录但非开放获取"}


# =============================================================================
# 三、PMC 全文 XML（比 PDF 更好解析）
# =============================================================================
def find_by_pmc(pmcid: str) -> dict:
    """取 PMC 的全文 XML（纯文本，最适合喂给 AI）。"""
    pmcid = str(pmcid or "").strip()
    if not pmcid:
        return {"ok": False, "source": "PMC", "xml_url": "", "note": "缺少 PMCID"}
    if not pmcid.upper().startswith("PMC"):
        pmcid = "PMC" + pmcid
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/"
           f"{pmcid}/fullTextXML")
    ok, raw, msg = _http_get(url, accept="application/xml")
    if not ok or len(raw) < 500:
        return {"ok": False, "source": "PMC", "xml_url": "", "note": msg}
    text = _xml_to_text(raw.decode("utf-8", errors="replace"))
    if len(text) < 300:
        return {"ok": False, "source": "PMC", "xml_url": "", "note": "XML 正文过短"}
    return {"ok": True, "source": "PMC", "xml_url": url, "text": text,
            "chars": len(text), "note": "已获取 PMC 全文 XML"}


def _xml_to_text(xml: str) -> str:
    """把 JATS/PMC XML 转纯文本，保留段落结构。"""
    s = xml
    s = re.sub(r"<(ref-list|back)[\s\S]*?</\1>", " ", s, flags=re.I)  # 参考文献去掉
    s = re.sub(r"</(p|sec|title|abstract|caption)>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = (s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
          .replace("&#x000a0;", " "))
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


# =============================================================================
# 四、Semantic Scholar（补充 OA PDF）
# =============================================================================
def find_by_semanticscholar(doi: str = "", title: str = "") -> dict:
    if not doi and not title:
        return {"ok": False, "source": "Semantic Scholar", "pdf_url": "", "note": "缺少检索词"}
    if doi:
        url = (f"https://api.semanticscholar.org/graph/v1/paper/DOI:{urllib.parse.quote(doi)}"
               "?fields=title,isOpenAccess,openAccessPdf,externalIds")
        ok, data, msg = _http_json(url)
    else:
        url = ("https://api.semanticscholar.org/graph/v1/paper/search?"
               + urllib.parse.urlencode({"query": title[:200], "limit": 1,
                                         "fields": "title,isOpenAccess,openAccessPdf"}))
        ok, data, msg = _http_json(url)
        if ok and isinstance(data, dict):
            lst = data.get("data") or []
            data = lst[0] if lst else None
    if not ok or not isinstance(data, dict):
        return {"ok": False, "source": "Semantic Scholar", "pdf_url": "", "note": msg}
    oa = data.get("openAccessPdf") or {}
    pdf_url = oa.get("url", "") if isinstance(oa, dict) else ""
    return {"ok": bool(pdf_url), "source": "Semantic Scholar", "pdf_url": pdf_url,
            "is_oa": bool(data.get("isOpenAccess")),
            "note": "" if pdf_url else "无开放获取 PDF"}


# =============================================================================
# 五、预印本（arXiv / bioRxiv / medRxiv）
# =============================================================================
def find_preprint(title: str) -> dict:
    """按题名在预印本平台找。命中率不高，但能覆盖未正式发表的研究。"""
    t = str(title or "").strip()
    if len(t) < 10:
        return {"ok": False, "source": "预印本", "pdf_url": "", "note": "题名过短"}
    q = urllib.parse.quote(f'ti:"{t[:180]}"')
    url = f"http://export.arxiv.org/api/query?search_query={q}&max_results=1"
    ok, raw, msg = _http_get(url, accept="application/atom+xml")
    if ok and raw:
        txt = raw.decode("utf-8", errors="replace")
        m = re.search(r"<id>(http://arxiv\.org/abs/[^<]+)</id>", txt)
        if m:
            abs_url = m.group(1)
            pdf_url = abs_url.replace("/abs/", "/pdf/")
            return {"ok": True, "source": "arXiv", "pdf_url": pdf_url,
                    "landing": abs_url, "note": "命中 arXiv 预印本"}
    return {"ok": False, "source": "预印本", "pdf_url": "", "note": "未在预印本平台找到"}


# =============================================================================
# 六、中文库说明
# =============================================================================
CNKI_NOTE = (
    "知网 / 万方 / 维普均无公开的开放获取接口，程序不会也不能绕过订阅限制去取全文。"
    "如需这些库的全文，请在机构网络下从原库下载 PDF 或 CAJ，再用「上传全文」补入——"
    "本工具已支持 CAJ 解析。"
)


# =============================================================================
# 七、总调度：为一批文献自主搜寻全文
# =============================================================================
def locate_fulltext(record: dict, email: str = "",
                    allow_download: bool = True,
                    max_bytes: int = 40 * 1024 * 1024) -> dict:
    """为单条文献按优先级搜寻全文。

    返回
    ----
    dict：
      found        是否拿到可用全文
      text         全文纯文本（可能为空）
      source       命中的来源
      pdf_url      可下载的 PDF 地址
      landing      落地页
      tried        各来源的尝试结果（用于界面透明展示）
      warnings     说明与限制
    """
    doi = str(record.get("doi") or "").strip()
    pmid = str(record.get("pmid") or "").strip()
    pmcid = str(record.get("pmcid") or "").strip()
    title = str(record.get("title") or "")
    tried: list[dict] = []
    warnings: list[str] = []

    # ---- PMC 全文 XML（最省事，直接得纯文本）----
    if pmcid:
        r = find_by_pmc(pmcid)
        tried.append({"来源": "PMC 全文 XML", "结果": "成功" if r["ok"] else r["note"]})
        if r["ok"]:
            return {"found": True, "text": r["text"], "source": "PMC",
                    "pdf_url": "", "landing": "", "tried": tried, "warnings": warnings}

    # ---- Europe PMC（可给出 PMCID 与 PDF）----
    if doi or pmid:
        r = find_by_europepmc(doi=doi, pmid=pmid)
        tried.append({"来源": "Europe PMC",
                      "结果": "成功" if r["ok"] else r.get("note", "未命中")})
        if r.get("pmcid") and not pmcid:
            r2 = find_by_pmc(r["pmcid"])
            if r2["ok"]:
                tried.append({"来源": "PMC 全文 XML（由 Europe PMC 指引）", "结果": "成功"})
                return {"found": True, "text": r2["text"], "source": "PMC",
                        "pdf_url": "", "landing": r.get("landing", ""),
                        "tried": tried, "warnings": warnings}
        if r["ok"] and r.get("pdf_url") and allow_download:
            ok, raw, msg = _http_get(r["pdf_url"], timeout=60,
                                     accept="application/pdf")
            if ok and raw[:4] == b"%PDF":
                tried.append({"来源": "Europe PMC PDF 下载", "结果": "成功"})
                return {"found": True, "text": "", "pdf_bytes": raw, "source": "Europe PMC",
                        "pdf_url": r["pdf_url"], "landing": r.get("landing", ""),
                        "tried": tried, "warnings": warnings}
            tried.append({"来源": "Europe PMC PDF 下载", "结果": msg})

    # ---- Unpaywall ----
    if doi:
        r = find_by_unpaywall(doi, email=email)
        tried.append({"来源": "Unpaywall",
                      "结果": ("找到 OA 副本" if r.get("pdf_url")
                               else r.get("note", "未命中"))})
        if r.get("pdf_url") and allow_download:
            ok, raw, msg = _http_get(r["pdf_url"], timeout=60, accept="application/pdf")
            if ok and raw[:4] == b"%PDF":
                tried.append({"来源": "Unpaywall PDF 下载", "结果": "成功"})
                return {"found": True, "text": "", "pdf_bytes": raw, "source": "Unpaywall",
                        "pdf_url": r["pdf_url"], "landing": r.get("landing", ""),
                        "tried": tried, "warnings": warnings}
            tried.append({"来源": "Unpaywall PDF 下载", "结果": msg})
            # 拿不到 PDF 但至少有落地页，交给用户自己点
            if r.get("landing"):
                warnings.append("已找到开放获取落地页，但自动下载失败，可直接打开链接手动下载")
                return {"found": False, "text": "", "source": "Unpaywall",
                        "pdf_url": r.get("pdf_url", ""), "landing": r["landing"],
                        "tried": tried, "warnings": warnings}

    # ---- Semantic Scholar ----
    if doi or title:
        r = find_by_semanticscholar(doi=doi, title=title)
        tried.append({"来源": "Semantic Scholar",
                      "结果": "有 OA PDF" if r["ok"] else r.get("note", "未命中")})
        if r["ok"] and allow_download:
            ok, raw, msg = _http_get(r["pdf_url"], timeout=60, accept="application/pdf")
            if ok and raw[:4] == b"%PDF":
                tried.append({"来源": "Semantic Scholar PDF 下载", "结果": "成功"})
                return {"found": True, "text": "", "pdf_bytes": raw,
                        "source": "Semantic Scholar", "pdf_url": r["pdf_url"],
                        "landing": r["pdf_url"], "tried": tried, "warnings": warnings}
            tried.append({"来源": "Semantic Scholar PDF 下载", "结果": msg})

    # ---- 预印本 ----
    if title:
        r = find_preprint(title)
        tried.append({"来源": "预印本平台", "结果": "命中" if r["ok"] else r.get("note", "")})
        if r["ok"] and allow_download:
            ok, raw, msg = _http_get(r["pdf_url"], timeout=60, accept="application/pdf")
            if ok and raw[:4] == b"%PDF":
                tried.append({"来源": "预印本 PDF 下载", "结果": "成功"})
                return {"found": True, "text": "", "pdf_bytes": raw,
                        "source": r["source"], "pdf_url": r["pdf_url"],
                        "landing": r.get("landing", ""), "tried": tried,
                        "warnings": warnings}

    # ---- 都没找到 ----
    if not doi and not pmid and not pmcid:
        warnings.append("该记录缺少 DOI/PMID/PMCID，无法自动定位；"
                        "建议先补齐标识或用「上传全文」")
    warnings.append("未在开放获取来源找到可用全文")
    if record.get("source_db") in ("知网", "万方", "维普"):
        warnings.append(CNKI_NOTE)
    return {"found": False, "text": "", "source": "", "pdf_url": "", "landing": "",
            "tried": tried, "warnings": warnings}


def locate_batch(records: list[dict], email: str = "",
                 limit: int = 30, pause: float = 0.6,
                 progress=None) -> dict:
    """批量搜寻。返回成功/失败清单与统计。

    limit 用于控制单次请求量（外部接口有速率限制，且用户按量计费时更可控）。
    """
    results = []
    n = min(len(records), limit)
    for i in range(n):
        rec = records[i]
        if progress:
            progress(i / max(n, 1), f"正在搜寻 {i + 1}/{n}：{str(rec.get('title',''))[:40]}")
        try:
            res = locate_fulltext(rec, email=email)
        except Exception as e:
            res = {"found": False, "text": "", "source": "",
                   "pdf_url": "", "landing": "", "tried": [],
                   "warnings": [f"搜寻异常：{type(e).__name__}: {e}"]}
        results.append({
            "title": rec.get("title", ""),
            "doi": rec.get("doi", ""),
            "found": res["found"],
            "source": res.get("source", ""),
            "pdf_url": res.get("pdf_url", ""),
            "landing": res.get("landing", ""),
            "chars": len(res.get("text", "") or ""),
            "text": res.get("text", ""),
            "pdf_bytes": res.get("pdf_bytes", b""),
            "tried": res.get("tried", []),
            "warnings": res.get("warnings", []),
        })
        if i < n - 1:
            time.sleep(pause)
    if progress:
        progress(1.0, f"完成：{sum(1 for r in results if r['found'])}/{n} 篇找到全文")
    return {
        "results": results,
        "attempted": n,
        "found": sum(1 for r in results if r["found"]),
        "skipped": max(0, len(records) - n),
    }
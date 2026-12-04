"""进度持久化：让用户退出后能接着做，而不是从头再来。

为什么需要专门做这件事
----------------------
Streamlit 的 ``session_state`` 绑定在浏览器会话上，**刷新或关闭页面即清空**；
服务器上的临时工作区也会随会话被清理。所以默认行为就是"一退出全没了"。

本模块提供三级持久化，按"用户操作成本"从低到高排列：

**第 1 级：浏览器自动记忆（无需任何操作）**
  把最近一次的项目快照写进浏览器 localStorage，用户重新打开时自动提示恢复。
  容量约 5MB，足够存题录与筛选记录；存不下（如大量全文正文）时自动降级，
  只保存"轻量快照"，并明确告知哪些内容没被保存。

**第 2 级：项目码（换设备也能用）**
  把快照压缩后编码成一段短字符串（项目码）。用户复制保存，下次粘贴即可恢复。
  适合跨设备、或清理浏览器后恢复。

**第 3 级：文件存档（长期归档、交给合作者）**
  导出为 project.json / ZIP，已有实现，复用 workspace.export_project。

安全与隐私边界
--------------
* 三级方案都**只在本机与用户的浏览器内流转**，不上传任何服务器或第三方
* 项目码含题录与筛选信息，属于研究过程数据，界面会提示不要公开发送
* 服务器不保存用户项目（仍是会话隔离），避免多用户数据混存的风险
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from datetime import datetime

# 需要持久化的字段（与 workspace._EXPORT_KEYS 保持一致，另加全文轻量索引）
PERSIST_KEYS = (
    "project", "papers", "screened", "archived", "logs", "strategies",
    "dedup_stats", "meta_data", "dta_data",
)

SCHEMA = "metamate-snapshot/1"
CODE_PREFIX = "MM1-"

# 浏览器 localStorage 的实用容量上限（约 5MB，留出余量）
LOCALSTORAGE_BUDGET = 4_000_000


# =============================================================================
# 一、轻量序列化（不带 pandas 依赖，便于在任何环境还原）
# =============================================================================
def _jsonable(obj):
    """把 DataFrame / numpy 等转成可 JSON 的普通结构。"""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    try:
        import numpy as np
        import pandas as pd
    except Exception:
        np = pd = None

    if pd is not None and isinstance(obj, pd.DataFrame):
        return {"__df__": obj.to_dict(orient="split")}
    if pd is not None and isinstance(obj, pd.Series):
        return obj.to_list()
    if np is not None and isinstance(obj, np.generic):
        return obj.item()
    if np is not None and isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    # 其他不可序列化对象：记类型名，避免静默丢失
    return {"__repr__": f"<{type(obj).__name__}>"}


def _revive(obj):
    """还原 DataFrame。"""
    if isinstance(obj, dict):
        if "__df__" in obj:
            try:
                import pandas as pd
                d = obj["__df__"]
                return pd.DataFrame(data=d.get("data", []),
                                    index=d.get("index"),
                                    columns=d.get("columns"))
            except Exception:
                return None
        if "__repr__" in obj:
            return None
        return {k: _revive(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_revive(v) for v in obj]
    return obj


def build_snapshot(state: dict, note: str = "") -> dict:
    """从 session_state 生成快照字典。"""
    data = {}
    for key in PERSIST_KEYS:
        if key in state and state[key] is not None:
            data[key] = _jsonable(state[key])
    return {
        "schema": SCHEMA,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": note,
        "data": data,
    }


def snapshot_digest(snapshot: dict) -> str:
    """快照指纹：用于判断"内容是否真的变了"，避免重复写入。"""
    raw = json.dumps(snapshot.get("data", {}), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def snapshot_size(snapshot: dict) -> int:
    """快照的 JSON 字节数，用于容量判断。"""
    return len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8"))


# =============================================================================
# 二、项目码：压缩 + Base64，可复制粘贴
# =============================================================================
def encode_project_code(snapshot: dict) -> str:
    """把快照编码成项目码字符串。

    格式：MM1-<base64url(zlib(json))>
    用 urlsafe base64 且去掉填充位，避免复制时被截断或转义。
    """
    raw = json.dumps(snapshot, ensure_ascii=False).encode("utf-8")
    comp = zlib.compress(raw, 9)
    b64 = base64.urlsafe_b64encode(comp).decode("ascii").rstrip("=")
    return CODE_PREFIX + b64


def decode_project_code(code: str) -> dict:
    """解析项目码，返回 {ok, error, snapshot}。"""
    s = (code or "").strip().replace("\n", "").replace("\r", "").replace(" ", "")
    if not s:
        return {"ok": False, "error": "项目码为空", "snapshot": None}
    if s.upper().startswith(CODE_PREFIX.strip().upper()):
        s = s[len(CODE_PREFIX):]
    # 补回 padding
    pad = (-len(s)) % 4
    try:
        comp = base64.urlsafe_b64decode(s + "=" * pad)
    except Exception as e:
        return {"ok": False, "error": f"项目码格式错误：{e}", "snapshot": None}
    try:
        raw = zlib.decompress(comp)
    except Exception:
        return {"ok": False, "error": "项目码内容无法解压，可能复制不完整", "snapshot": None}
    try:
        snap = json.loads(raw.decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": f"项目码内容解析失败：{e}", "snapshot": None}
    return _validate(snap)


def _validate(snap) -> dict:
    if not isinstance(snap, dict):
        return {"ok": False, "error": "项目数据格式不正确", "snapshot": None}
    if snap.get("schema") != SCHEMA:
        return {"ok": False,
                "error": f"版本不匹配（需要 {SCHEMA}，实际 {snap.get('schema')}）",
                "snapshot": None}
    if not isinstance(snap.get("data"), dict):
        return {"ok": False, "error": "项目数据缺少内容", "snapshot": None}
    return {"ok": True, "error": "", "snapshot": snap}


def snapshot_to_state(snapshot: dict) -> dict:
    """把快照还原成可写回 session_state 的字典。"""
    return {k: _revive(v) for k, v in (snapshot.get("data") or {}).items()
            if k in PERSIST_KEYS}


# =============================================================================
# 三、容量自适应：太大就降级保存
# =============================================================================
def shrink_for_storage(snapshot: dict, budget: int = LOCALSTORAGE_BUDGET) -> tuple[dict, list[str]]:
    """按体积逐级瘦身，返回 (快照, 被裁掉的项说明)。

    裁剪顺序（先丢最不影响"接着做"的内容）：
      1. 操作日志
      2. 原始检索记录 papers 中的摘要（screened 里还有一份，够筛选用）
      3. dta_data（诊断四格表可重新录入）
    绝不裁剪：project（纳排标准）、screened（筛选进度）、meta_data（已录入数据）
    """
    notes: list[str] = []
    snap = json.loads(json.dumps(snapshot, ensure_ascii=False))   # 深拷贝
    if snapshot_size(snap) <= budget:
        return snap, notes

    data = snap.get("data", {})

    if data.get("logs"):
        data["logs"] = []
        notes.append("操作日志（体积较大，已省略）")
        if snapshot_size(snap) <= budget:
            return snap, notes

    # 压缩 papers 里的摘要：筛选主要在 screened 上进行
    papers = data.get("papers")
    if isinstance(papers, list) and papers:
        trimmed = 0
        for p in papers:
            if isinstance(p, dict) and p.get("abstract") and len(str(p["abstract"])) > 120:
                p["abstract"] = str(p["abstract"])[:120] + "…"
                trimmed += 1
        if trimmed:
            notes.append(f"检索记录中 {trimmed} 篇的摘要被截断（不影响筛选，筛选数据完整）")
        if snapshot_size(snap) <= budget:
            return snap, notes

    if data.get("dta_data"):
        data["dta_data"] = None
        notes.append("诊断四格表数据（可在第 5 步重新录入）")
        if snapshot_size(snap) <= budget:
            return snap, notes

    # 仍然过大：把 screened 的摘要也压缩
    screened = data.get("screened")
    if isinstance(screened, list) and screened:
        for p in screened:
            if isinstance(p, dict) and p.get("abstract") and len(str(p["abstract"])) > 200:
                p["abstract"] = str(p["abstract"])[:200] + "…"
        notes.append("筛选记录的摘要被截断至 200 字（纳排判断与决策完整保留）")
        if snapshot_size(snap) <= budget:
            return snap, notes

    # 还超：把 screened 摘要压缩到 80 字（保留可判断的最低限度）
    if isinstance(screened, list) and screened:
        for p in screened:
            if isinstance(p, dict) and p.get("abstract") and len(str(p["abstract"])) > 80:
                p["abstract"] = str(p["abstract"])[:80] + "…"
        notes.append("筛选记录摘要进一步截断至 80 字")
        if snapshot_size(snap) <= budget:
            return snap, notes

    # 依然超：清空 screened 摘要（决策、题名、DOI 全部保留，
    # 用户仍能看到筛到哪一步，只是摘要需重新从检索记录里看）
    if isinstance(screened, list) and screened:
        for p in screened:
            if isinstance(p, dict):
                p["abstract"] = ""
        notes.append("筛选记录的摘要已清空（题名、DOI、纳入排除决策均完整保留）")
        if snapshot_size(snap) <= budget:
            return snap, notes

    # 极端情况：papers 只保留题录骨架
    if isinstance(papers, list) and papers:
        keep = ("title", "doi", "pmid", "year", "journal", "first_author",
                "source_db", "final_decision", "exclude_reason")
        data["papers"] = [{k: p.get(k, "") for k in keep if isinstance(p, dict)}
                          for p in papers]
        notes.append("检索记录仅保留题录字段（题名/DOI/年份/期刊）")
        if snapshot_size(snap) <= budget:
            return snap, notes

    # 最后手段：只保留最核心的项目设置、筛选决策与分析数据
    if isinstance(screened, list) and screened:
        slim = []
        for p in screened:
            if not isinstance(p, dict):
                continue
            slim.append({k: p.get(k, "") for k in
                         ("title", "doi", "final_decision", "exclude_reason",
                          "ai_decision", "decision_reason")})
        data["screened"] = slim
        data["papers"] = []
        notes.append("已启用最精简模式：仅保留项目设置、筛选决策与分析数据")
        if snapshot_size(snap) <= budget:
            return snap, notes

    # 仍然超预算：返回精简后的结果并如实告知（不静默失败）
    notes.append(f"⚠️ 数据量过大（{snapshot_size(snap)//1024} KB），"
                 f"超出浏览器存储上限，建议改用「项目码」或「下载存档」保存")
    return snap, notes


# =============================================================================
# 四、恢复提示文案
# =============================================================================
def describe_snapshot(snapshot: dict) -> str:
    """把快照内容概括成一句人话，用于恢复确认。"""
    d = snapshot.get("data", {})
    saved = snapshot.get("saved_at", "未知时间")
    proj = d.get("project") or {}
    name = proj.get("name") or "未命名项目"
    n_papers = len(d.get("papers") or [])
    n_screened = len(d.get("screened") or [])
    n_decided = sum(1 for s in (d.get("screened") or [])
                    if isinstance(s, dict) and s.get("final_decision"))
    has_meta = bool(d.get("meta_data"))
    parts = [f"项目「{name}」", f"保存于 {saved}"]
    if n_papers:
        parts.append(f"检索记录 {n_papers} 篇")
    if n_screened:
        parts.append(f"待筛 {n_screened} 篇（已判定 {n_decided} 篇）")
    if has_meta:
        parts.append("已录入分析数据")
    return "，".join(parts)


# =============================================================================
# 五、前端脚本：浏览器自动记忆
# =============================================================================
_LOCALSTORAGE_TEMPLATE = """
<script>
(function() {
  const KEY = "metamate_snapshot_v1";
  const PAYLOAD_ID = "__PAYLOAD_ID__";
  const MODE = "__MODE__";   // save | load

  const el = document.getElementById(PAYLOAD_ID);
  if (!el) return;
  const payload = el.textContent || "";

  try {
    if (MODE === "save") {
      localStorage.setItem(KEY, payload);
      const badge = document.getElementById(PAYLOAD_ID + "_status");
      if (badge) {
        const bytes = new Blob([payload]).size;
        badge.textContent = "已自动保存到本浏览器（" + (bytes / 1024).toFixed(0) + " KB）";
        badge.style.color = "#059669";
      }
    } else if (MODE === "load") {
      const saved = localStorage.getItem(KEY);
      const box = document.getElementById(PAYLOAD_ID + "_out");
      if (box) { box.value = saved || ""; }
    }
  } catch (e) {
    const badge = document.getElementById(PAYLOAD_ID + "_status");
    if (badge) {
      badge.textContent = "浏览器存储不可用（可能处于隐私模式或空间不足）";
      badge.style.color = "#b45309";
    }
  }
})();
</script>
"""


def localstorage_save_html(payload: str, block_id: str = "mm_ls") -> str:
    """生成把快照写入浏览器 localStorage 的 HTML 片段。

    注意：Streamlit 的 st.html 默认不执行 JavaScript，
    因此这里用 iframe（st.components.v1.html）承载；调用方负责渲染。
    """
    script = (_LOCALSTORAGE_TEMPLATE
              .replace("__PAYLOAD_ID__", block_id)
              .replace("__MODE__", "save"))
    safe = (payload.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return (
        f'<div style="font-size:13px">'
        f'<span id="{block_id}_status" style="color:#6b7280">正在保存…</span></div>'
        f'<pre id="{block_id}" style="display:none">{safe}</pre>'
        f"{script}"
    )


def localstorage_load_html(block_id: str = "mm_ls_load") -> str:
    """生成从 localStorage 读取快照并放进文本框的 HTML 片段。

    由于浏览器安全限制，脚本无法直接回写 Streamlit 的会话；
    这里把内容填进一个 textarea，用户点"载入"即可。
    """
    script = (_LOCALSTORAGE_TEMPLATE
              .replace("__PAYLOAD_ID__", block_id)
              .replace("__MODE__", "load"))
    return (
        f'<textarea id="{block_id}_out" style="width:100%;height:90px;font-family:monospace;'
        f'font-size:11px;border:1px solid #e5e7eb;border-radius:6px;padding:8px" '
        f'placeholder="（这里会显示本浏览器保存的项目码；为空说明此前未保存过）"></textarea>'
        f'<pre id="{block_id}" style="display:none"></pre>'
        f"{script}"
    )
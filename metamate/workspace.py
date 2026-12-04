"""多用户隔离与项目存档。

多用户并行的真实风险点
----------------------
Streamlit 的 ``st.session_state`` 本身是「每个浏览器会话一份」，天然隔离。
真正会让并行用户互相污染的是**进程级共享状态**：

1. **写文件到固定路径**：v1 曾把 ``meta_data.csv``、R 脚本写到 ``meta_project/``，
   两个用户同时点「生成」会互相覆盖。本模块改为按会话 ID 隔离的临时目录。
2. **模块级可变变量**：任何在模块顶层定义、被请求改写且不随会话重建的对象，
   都会在多线程下串数据。本模块不保存任何可变全局状态。
3. **上传文件的缓存键**：``@st.cache_data`` 的函数参数若不含足够的区分信息，
   不同用户的同名文件可能命中共用缓存。本模块统一用「内容哈希」作键。

隔离策略
--------
* 每个会话拥有唯一的 ``workspace_id``（由 ``st.session_state`` 内的随机 ID 派生）
* 工作目录：``<tmp>/metamate_ws/<workspace_id>/``，会话结束即清理
* 所有落盘产物（CSV / R 脚本 / 报告）都在该目录内，同名文件也不会冲突
* 提供导出/导入功能：用户可把整个项目存成单个 JSON 带走，刷新页面不丢数据
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from datetime import datetime, timedelta

# 工作区根目录：放在系统临时目录下，容器/云主机重启自动清空
WORKSPACE_ROOT = os.path.join(tempfile.gettempdir(), "metamate_ws")

# 工作区空闲多久后视为可清理（多用户并行时不能立刻删别人的）
WORKSPACE_TTL_HOURS = 12


# =============================================================================
# 一、会话工作区
# =============================================================================
def new_workspace_id() -> str:
    """生成会话唯一工作区 ID。"""
    return uuid.uuid4().hex[:16]


def ensure_root() -> str:
    os.makedirs(WORKSPACE_ROOT, exist_ok=True)
    return WORKSPACE_ROOT


def workspace_dir(workspace_id: str) -> str:
    """返回该会话的私有目录（自动创建）。路径做了安全校验，防目录穿越。"""
    safe = re.sub(r"[^a-zA-Z0-9_\-]", "", str(workspace_id)) or "default"
    path = os.path.join(ensure_root(), safe)
    os.makedirs(path, exist_ok=True)
    return path


def write_private(workspace_id: str, filename: str, data: bytes | str) -> str:
    """把内容写入会话私有目录，返回绝对路径。文件名同样做安全校验。"""
    safe_name = re.sub(r"[\\/:*?\"<>|]", "_", os.path.basename(str(filename)))[:120]
    if not safe_name:
        safe_name = "output.txt"
    path = os.path.join(workspace_dir(workspace_id), safe_name)
    if isinstance(data, (bytes, bytearray)):
        payload = bytes(data)
    else:
        payload = str(data).encode("utf-8")
    with open(path, "wb") as f:
        f.write(payload)
    return path


def read_private(workspace_id: str, filename: str, as_text: bool = False):
    """读取会话私有目录中的文件。

    as_text=False 返回 bytes（默认，避免调用方混淆类型）；
    as_text=True  按 UTF-8 解码返回 str。
    """
    safe_name = re.sub(r"[\\/:*?\"<>|]", "_", os.path.basename(str(filename)))[:120]
    path = os.path.join(workspace_dir(workspace_id), safe_name)
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        raw = f.read()
    return raw.decode("utf-8", errors="replace") if as_text else raw


def cleanup_workspace(workspace_id: str) -> bool:
    """删除单个会话的工作目录（会话结束时调用）。"""
    safe = re.sub(r"[^a-zA-Z0-9_\-]", "", str(workspace_id)) or ""
    if not safe:
        return False
    path = os.path.join(WORKSPACE_ROOT, safe)
    if os.path.isdir(path):
        try:
            shutil.rmtree(path, ignore_errors=True)
            return True
        except Exception:
            return False
    return False


def purge_stale(hours: int = WORKSPACE_TTL_HOURS) -> int:
    """清理长时间未修改的工作区。

    多用户并行环境下，只能清理明显过期的目录，不能动活跃会话。
    返回清理数量。
    """
    if not os.path.isdir(WORKSPACE_ROOT):
        return 0
    cutoff = time.time() - hours * 3600
    removed = 0
    try:
        entries = os.listdir(WORKSPACE_ROOT)
    except OSError:
        return 0
    for name in entries:
        path = os.path.join(WORKSPACE_ROOT, name)
        if not os.path.isdir(path):
            continue
        try:
            if os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


def workspace_stats() -> dict:
    """当前工作区占用情况（用于运维观察，不含任何用户数据内容）。"""
    if not os.path.isdir(WORKSPACE_ROOT):
        return {"count": 0, "size_mb": 0.0}
    count, size = 0, 0
    for name in os.listdir(WORKSPACE_ROOT):
        path = os.path.join(WORKSPACE_ROOT, name)
        if os.path.isdir(path):
            count += 1
            for root, _dirs, files in os.walk(path):
                for f in files:
                    try:
                        size += os.path.getsize(os.path.join(root, f))
                    except OSError:
                        pass
    return {"count": count, "size_mb": round(size / 1024 / 1024, 2)}


# =============================================================================
# 二、缓存键：用内容哈希避免跨用户命中
# =============================================================================
def content_key(*parts) -> str:
    """把若干内容拼成稳定的缓存键。

    ``@st.cache_data`` 的参数里必须带上这个键，否则不同用户上传同名但
    内容不同的文件时会互相命中缓存（这是多用户部署最常见的隐蔽 bug）。
    """
    h = hashlib.sha256()
    for p in parts:
        if isinstance(p, (bytes, bytearray)):
            h.update(bytes(p))
        else:
            h.update(str(p).encode("utf-8", "replace"))
        h.update(b"\x1f")
    return h.hexdigest()[:32]


# =============================================================================
# 三、项目存档：单个 JSON 带走全部数据
# =============================================================================
PROJECT_SCHEMA = "metamate-project/1"

# 存档时保留的字段（排除函数、控件内部状态等不可序列化内容）
_EXPORT_KEYS = (
    "project", "papers", "screened", "archived", "logs", "strategies",
    "dedup_stats", "meta_data", "dta_data",
)


def _jsonable(obj):
    """把 pandas 对象、numpy 标量等转成可 JSON 序列化的结构。"""
    try:
        import numpy as np
        import pandas as pd
    except Exception:
        np = pd = None

    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if pd is not None and isinstance(obj, pd.DataFrame):
        return {"__type__": "DataFrame", "data": obj.to_dict(orient="split")}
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
    return str(obj)


def _revive(obj):
    """还原 DataFrame。"""
    if isinstance(obj, dict):
        if obj.get("__type__") == "DataFrame":
            try:
                import pandas as pd
                data = obj.get("data") or {}
                return pd.DataFrame(
                    data=data.get("data", []),
                    index=data.get("index"),
                    columns=data.get("columns"),
                )
            except Exception:
                return None
        return {k: _revive(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_revive(v) for v in obj]
    return obj


def export_project(state: dict, note: str = "") -> bytes:
    """把当前项目打包成单个 JSON 字节流（可下载留存 / 换设备继续）。"""
    payload = {
        "schema": PROJECT_SCHEMA,
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": note,
        "data": {},
    }
    for key in _EXPORT_KEYS:
        if key in state:
            payload["data"][key] = _jsonable(state[key])
    raw = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
    return raw


def import_project(data: bytes | str) -> dict:
    """读入项目存档，返回可写回 session_state 的字典。"""
    if isinstance(data, (bytes, bytearray)):
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("utf-8", errors="replace")
    else:
        text = data

    try:
        payload = json.loads(text)
    except Exception as e:
        return {"ok": False, "error": f"不是有效的项目文件：{e}", "data": {}}

    if payload.get("schema") != PROJECT_SCHEMA:
        return {"ok": False,
                "error": f"文件版本不匹配（需要 {PROJECT_SCHEMA}，"
                         f"实际 {payload.get('schema', '未知')}）",
                "data": {}}

    restored = {}
    for key, value in (payload.get("data") or {}).items():
        if key in _EXPORT_KEYS:
            restored[key] = _revive(value)
    return {
        "ok": True, "error": "",
        "data": restored,
        "exported_at": payload.get("exported_at", ""),
        "note": payload.get("note", ""),
    }


# =============================================================================
# 四、多格式打包下载（便于把整个项目交给合作者）
# =============================================================================
def export_bundle(state: dict, extra_files: dict[str, bytes] | None = None) -> bytes:
    """打包成 ZIP：项目存档 + 各表格的 CSV + 图表 SVG。"""
    import pandas as pd

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.json", export_project(state))

        def add_df(name: str, df) -> None:
            if isinstance(df, pd.DataFrame) and len(df):
                z.writestr(name, df.to_csv(index=False).encode("utf-8-sig"))

        add_df("01_检索记录.csv", state.get("papers"))
        if state.get("papers"):
            try:
                add_df("01_检索记录.csv", pd.DataFrame(state["papers"]))
            except Exception:
                pass
        if state.get("screened"):
            try:
                add_df("02_筛选结果.csv", pd.DataFrame(state["screened"]))
            except Exception:
                pass
        if state.get("archived"):
            try:
                add_df("03_归档排除.csv", pd.DataFrame(state["archived"]))
            except Exception:
                pass
        meta = state.get("meta_data")
        if isinstance(meta, pd.DataFrame) and len(meta):
            add_df("04_分析数据.csv", meta)
        if state.get("logs"):
            try:
                add_df("05_操作日志.csv", pd.DataFrame(state["logs"]))
            except Exception:
                pass

        for name, content in (extra_files or {}).items():
            z.writestr(name, content)

        readme = (
            "MetaMate 项目导出包\n"
            f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            "project.json   —— 完整项目存档，可在 MetaMate 的「报告与导出」页导入继续\n"
            "*.csv          —— 各环节数据表，可直接用 Excel 打开\n\n"
            "注意：本包含文献题录与筛选记录，属研究过程数据，请按机构要求保管。\n"
        )
        z.writestr("说明.txt", readme.encode("utf-8-sig"))
    return buf.getvalue()


# =============================================================================
# 五、会话级隐私提示
# =============================================================================
PRIVACY_NOTE = (
    "**数据隔离说明**：每位访问者拥有独立的会话空间，检索记录、筛选结果与分析数据"
    "互不可见；页面刷新或关闭后会话数据即释放。中途需要保留进度时，"
    "请在「报告与导出」页下载项目存档，下次导入即可继续。"
)


def session_fingerprint(workspace_id: str) -> str:
    """会话指纹（只用于界面显示，不含任何个人信息）。"""
    return (workspace_id or "")[:8].upper()
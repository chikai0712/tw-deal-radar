"""Meta 官方 Threads Graph API 自動發文模組（防限流版：主文＋第一則回覆放分潤連結）。

支援兩種憑證模式（絕不把 Token 寫進程式碼或 Git）：
  1. 獨立帳號模式（推薦全品類省錢導購）：在 tw-deal-radar/.env 填入
     THREADS_USER_ID 與 THREADS_ACCESS_TOKEN。
  2. 共用模式（適合與 AI 條條通共用）：於 .env 設定
     THREADS_ENV_FALLBACK_PATH=/Users/<user>/Desktop/Project/07-Personal/ai-video-studio/.env.local
     或執行時傳入 --threads-env <路徑>，動態讀取而不複製密鑰檔。

草稿格式（drafts/YYYY-MM-DD/threads.md）：
  主文內容（純台灣口語、不放外連避免限流）
  ---REPLY---
  第一則回覆內容（分潤連結＋利益揭露警語）
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT

THREADS_API_BASE = "https://graph.threads.net/v1.0"
REPLY_SEPARATOR = "---REPLY---"
THREADS_MAX_CHARS = 500
URL_RE = re.compile(r"https?://\S+")


def _parse_dotenv_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists() or not path.is_file():
        return out
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            out[k] = v
    return out


def resolve_threads_credentials(
    *,
    env_file: Optional[Path] = None,
    fallback_env_file: Optional[Path] = None,
) -> dict[str, str]:
    """依序從環境變數 → 專案 .env → 指定共用 .env.local 讀取 Threads 憑證（不印出 Token）。"""
    local_env = _parse_dotenv_file(env_file or (PROJECT_ROOT / ".env"))

    def _get(key: str) -> str:
        return (os.getenv(key) or local_env.get(key) or "").strip()

    token = _get("THREADS_ACCESS_TOKEN")
    user_id = _get("THREADS_USER_ID")
    source = "env_or_local_dotenv" if token else ""

    if not token:
        fb_raw = str(fallback_env_file) if fallback_env_file else _get("THREADS_ENV_FALLBACK_PATH")
        if fb_raw:
            fb_path = Path(os.path.expandvars(fb_raw)).expanduser()
            fb_env = _parse_dotenv_file(fb_path)
            token = (fb_env.get("THREADS_ACCESS_TOKEN") or "").strip()
            if not user_id:
                user_id = (fb_env.get("THREADS_USER_ID") or "").strip()
            if token:
                source = f"fallback:{fb_path.name}"

    return {
        "access_token": token,
        "user_id": user_id,
        "source": source or "unconfigured",
    }


def split_threads_draft(raw_text: str, explicit_reply: str = "") -> tuple[str, str]:
    """將草稿切分為 (主文, 回覆原文)。支援 ---REPLY--- 分隔線或獨立回覆檔。

    不做靜默字數截斷，確保呼叫端可完整檢視所有分潤連結，再由 split_reply_chunks 安全分段。
    """
    text = (raw_text or "").strip()
    reply = (explicit_reply or "").strip()
    if REPLY_SEPARATOR in text:
        parts = text.split(REPLY_SEPARATOR, 1)
        main_body = parts[0].strip()
        parsed_reply = parts[1].strip()
        return main_body, (reply or parsed_reply)
    return text, reply


def _expand_oversized_line(line: str, budget: int) -> list[str]:
    """若單行超過單則預算，優先把『商品名 + URL』拆成兩行，絕不從網址中間截斷。"""
    if len(line) <= budget:
        return [line]

    m = URL_RE.search(line)
    if m:
        before = line[: m.start()].strip()
        url_part = line[m.start() : m.end()]
        after = line[m.end() :].strip()
        parts = [p for p in (before, url_part, after) if p]
        if len(parts) > 1 and all(len(p) <= budget for p in parts):
            return parts

    raise ValueError(
        f"回覆內有單行內容達 {len(line)} 字，超過單則安全上限 {budget} 字；"
        "為避免截斷分潤連結已中止，請縮短該網址或分行。"
    )


def _pack_lines_into_chunks(lines: list[str], budget: int) -> list[str]:
    """依行打包成多個不超過 budget 字的區塊，保留行順序且不切斷任何一行。"""
    expanded: list[str] = []
    for raw_line in lines:
        expanded.extend(_expand_oversized_line(raw_line, budget))

    chunks: list[str] = []
    buf: list[str] = []
    for line in expanded:
        if not buf and not line.strip():
            continue
        candidate = "\n".join(buf + [line]).strip()
        if len(candidate) <= budget:
            buf.append(line)
        else:
            if buf:
                chunks.append("\n".join(buf).strip())
            buf = [line] if line.strip() else []
    if buf:
        tail = "\n".join(buf).strip()
        if tail:
            chunks.append(tail)
    return chunks


def split_reply_chunks(reply_text: str, max_chars: int = THREADS_MAX_CHARS) -> list[str]:
    """將 Threads 回覆安全分段（每則 <= max_chars 字），絕不截斷網址或漏掉商品。

    - <= max_chars：原樣回傳 1 則（不加序號）。
    - > max_chars：按行切分為多則串接回覆，並自動加上 (1/N)、(2/N)... 標記。
    """
    text = (reply_text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    lines = text.splitlines()
    # 先以預留 "(9/9)\n" (6 字) 試算，若總段數 >= 10 再用實際最大前綴寬度重算一次
    reserve = 8
    for _ in range(3):
        budget = max_chars - reserve
        if budget <= 20:
            raise ValueError(f"max_chars={max_chars} 過小，無法安全分段")
        bodies = _pack_lines_into_chunks(lines, budget)
        total = len(bodies)
        needed_reserve = len(f"({total}/{total})\n")
        if needed_reserve <= reserve:
            if total == 1:
                return bodies
            formatted = [f"({idx}/{total})\n{body}" for idx, body in enumerate(bodies, start=1)]
            if all(len(c) <= max_chars for c in formatted):
                return formatted
        reserve = needed_reserve

    raise ValueError("無法在字數上限內完成 Threads 回覆分段")


def _get_json(url: str, timeout: int = 30) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Threads GET HTTP {err.code}: {body}") from err


def _post_form(url: str, params: dict[str, str], timeout: int = 45) -> dict[str, Any]:
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Threads POST HTTP {err.code}: {body}") from err


def threads_whoami(
    *,
    env_file: Optional[Path] = None,
    fallback_env_file: Optional[Path] = None,
) -> dict[str, Any]:
    """查詢目前生效的 Threads 帳號 handle 與 ID，確認不會發錯帳號。"""
    creds = resolve_threads_credentials(env_file=env_file, fallback_env_file=fallback_env_file)
    token = creds["access_token"]
    if not token:
        return {"ok": False, "error": "未設定 THREADS_ACCESS_TOKEN（請設定 .env 或傳入 --threads-env）"}
    me = _get_json(f"{THREADS_API_BASE}/me?fields=id,username&access_token={urllib.parse.quote(token)}")
    return {
        "ok": True,
        "source": creds["source"],
        "id": str(me.get("id") or ""),
        "username": str(me.get("username") or ""),
    }


def _resolve_user_id(user_id: str, token: str) -> str:
    if user_id:
        return user_id
    me = _get_json(f"{THREADS_API_BASE}/me?fields=id,username&access_token={urllib.parse.quote(token)}")
    return str(me["id"])


def publish_threads_post_with_reply(
    *,
    main_text: str,
    reply_text: str = "",
    dry_run: bool = True,
    env_file: Optional[Path] = None,
    fallback_env_file: Optional[Path] = None,
    reply_delay_sec: float = 6.0,
) -> dict[str, Any]:
    """發布 Threads 純文字主文＋自動串接回覆（超過 500 字自動安全分段，絕不截斷連結）。"""
    main_clean = (main_text or "").strip()
    reply_clean = (reply_text or "").strip()
    if not main_clean:
        return {"ok": False, "error": "Threads 主文內容為空"}
    if len(main_clean) > THREADS_MAX_CHARS:
        return {
            "ok": False,
            "error": (
                f"Threads 主文長度 {len(main_clean)} 字超過 {THREADS_MAX_CHARS} 字上限，"
                "為避免靜默截斷已拒絕發布，請精簡主文。"
            ),
            "main_chars": len(main_clean),
            "max_chars": THREADS_MAX_CHARS,
        }

    try:
        reply_chunks = split_reply_chunks(reply_clean, max_chars=THREADS_MAX_CHARS)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    creds = resolve_threads_credentials(env_file=env_file, fallback_env_file=fallback_env_file)
    has_external_url_in_main = bool(URL_RE.search(main_clean))
    chunk_summaries = [
        {"index": idx, "chars": len(ch), "preview": ch}
        for idx, ch in enumerate(reply_chunks, start=1)
    ]

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "credential_source": creds["source"],
            "token_configured": bool(creds["access_token"]),
            "main_chars": len(main_clean),
            "reply_chars": len(reply_clean),
            "reply_chunk_count": len(reply_chunks),
            "reply_chunks": chunk_summaries,
            "warning_url_in_main": has_external_url_in_main,
            "main_preview": main_clean,
            "reply_preview": reply_chunks[0] if reply_chunks else "",
        }

    token = creds["access_token"]
    if not token:
        return {"ok": False, "error": "未設定 THREADS_ACCESS_TOKEN，無法發布 Threads"}

    user_id = _resolve_user_id(creds["user_id"], token)

    # 1. 建立並發布主貼文
    c_main = _post_form(
        f"{THREADS_API_BASE}/{user_id}/threads",
        {"media_type": "TEXT", "text": main_clean, "access_token": token},
    )
    pub_main = _post_form(
        f"{THREADS_API_BASE}/{user_id}/threads_publish",
        {"creation_id": str(c_main["id"]), "access_token": token},
    )
    post_id = str(pub_main.get("id") or "")

    # 2. 若有回覆（放分潤連結＋分潤揭露），依序串接發佈所有分段，避免主文限流與截斷連結
    reply_ids: list[str] = []
    reply_warning = ""
    if post_id and reply_chunks:
        parent_id = post_id
        for idx, chunk_text in enumerate(reply_chunks, start=1):
            if reply_delay_sec > 0:
                time.sleep(reply_delay_sec)
            try:
                c_rep = _post_form(
                    f"{THREADS_API_BASE}/{user_id}/threads",
                    {
                        "media_type": "TEXT",
                        "text": chunk_text,
                        "reply_to_id": parent_id,
                        "access_token": token,
                    },
                )
                rep_cid = str(c_rep["id"])
                last_err: Optional[Exception] = None
                chunk_reply_id = ""
                for wait_s in (4, 6, 8):
                    if reply_delay_sec > 0:
                        time.sleep(wait_s)
                    try:
                        pub_rep = _post_form(
                            f"{THREADS_API_BASE}/{user_id}/threads_publish",
                            {"creation_id": rep_cid, "access_token": token},
                        )
                        chunk_reply_id = str(pub_rep.get("id") or "")
                        last_err = None
                        break
                    except Exception as exc:
                        last_err = exc
                if last_err is not None:
                    raise last_err
                if chunk_reply_id:
                    reply_ids.append(chunk_reply_id)
                    parent_id = chunk_reply_id
            except Exception as exc:
                reply_warning = (
                    f"主貼文已發布，但第 {idx}/{len(reply_chunks)} 則回覆分潤連結失敗：{exc}"
                )
                break

    return {
        "ok": True,
        "dry_run": False,
        "credential_source": creds["source"],
        "threads_post_id": post_id,
        "threads_reply_id": reply_ids[0] if reply_ids else "",
        "threads_reply_ids": reply_ids,
        "reply_chunk_count": len(reply_chunks),
        "reply_chunks": chunk_summaries,
        "reply_warning": reply_warning,
        "main_preview": main_clean,
        "reply_preview": reply_chunks[0] if reply_chunks else "",
    }

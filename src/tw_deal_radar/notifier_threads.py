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
    """將草稿切分為 (主文, 第一則回覆)。支援 ---REPLY--- 分隔線或獨立回覆檔。"""
    text = (raw_text or "").strip()
    reply = (explicit_reply or "").strip()
    if REPLY_SEPARATOR in text:
        parts = text.split(REPLY_SEPARATOR, 1)
        main_body = parts[0].strip()
        parsed_reply = parts[1].strip()
        return main_body[:THREADS_MAX_CHARS], (reply or parsed_reply)[:THREADS_MAX_CHARS]
    return text[:THREADS_MAX_CHARS], reply[:THREADS_MAX_CHARS]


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
    """發布 Threads 純文字主文＋自動第一則回覆（預設 dry_run=True，不對外發文）。"""
    main_clean = (main_text or "").strip()[:THREADS_MAX_CHARS]
    reply_clean = (reply_text or "").strip()[:THREADS_MAX_CHARS]
    if not main_clean:
        return {"ok": False, "error": "Threads 主文內容為空"}

    creds = resolve_threads_credentials(env_file=env_file, fallback_env_file=fallback_env_file)
    has_external_url_in_main = bool(URL_RE.search(main_clean))

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "credential_source": creds["source"],
            "token_configured": bool(creds["access_token"]),
            "main_chars": len(main_clean),
            "reply_chars": len(reply_clean),
            "warning_url_in_main": has_external_url_in_main,
            "main_preview": main_clean,
            "reply_preview": reply_clean,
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

    # 2. 若有第一則回覆（放分潤連結＋分潤揭露），自動自回避免主文限流
    reply_id = ""
    reply_warning = ""
    if post_id and reply_clean:
        if reply_delay_sec > 0:
            time.sleep(reply_delay_sec)
        try:
            c_rep = _post_form(
                f"{THREADS_API_BASE}/{user_id}/threads",
                {
                    "media_type": "TEXT",
                    "text": reply_clean,
                    "reply_to_id": post_id,
                    "access_token": token,
                },
            )
            rep_cid = str(c_rep["id"])
            last_err: Optional[Exception] = None
            for wait_s in (4, 6, 8):
                if reply_delay_sec > 0:
                    time.sleep(wait_s)
                try:
                    pub_rep = _post_form(
                        f"{THREADS_API_BASE}/{user_id}/threads_publish",
                        {"creation_id": rep_cid, "access_token": token},
                    )
                    reply_id = str(pub_rep.get("id") or "")
                    last_err = None
                    break
                except Exception as exc:
                    last_err = exc
            if last_err is not None:
                raise last_err
        except Exception as exc:
            reply_warning = f"主貼文已發布，但自動回覆分潤連結失敗：{exc}"

    return {
        "ok": True,
        "dry_run": False,
        "credential_source": creds["source"],
        "threads_post_id": post_id,
        "threads_reply_id": reply_id,
        "reply_warning": reply_warning,
        "main_preview": main_clean,
        "reply_preview": reply_clean,
    }

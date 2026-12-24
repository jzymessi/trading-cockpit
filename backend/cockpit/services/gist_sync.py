"""GitHub 私有 Gist 规则同步模块（仅同步脱敏后的标的与止损参数，绝不上传任何密钥或账号）。"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

GIST_FILENAME = "trading_cockpit_stops.json"


def mask_secret(val: str) -> str:
    raw = (val or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "***"
    return f"{raw[:4]}****{raw[-4:]}"


def _github_request(
    *,
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token.strip()}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "trading-cockpit-stop-monitor",
    }
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")[:200]
        raise RuntimeError(f"GitHub API HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub API 网络错误: {exc}") from exc


def sanitize_rules_for_sync(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """严格白名单过滤：只保留标的、方向、移动止损/固定止损参数，绝不携带任何密钥或账号信息。"""
    allowed_keys = (
        "id",
        "symbol",
        "side",
        "mode",
        "trail_value",
        "fixed_stop_price",
        "high_water_mark",
        "confirm_ticks",
        "cooldown_sec",
        "enabled",
        "note",
    )
    cleaned: list[dict[str, Any]] = []
    for r in rules:
        sym = str(r.get("symbol") or "").upper().strip()
        if not sym:
            continue
        item = {k: r.get(k) for k in allowed_keys if k in r}
        item["symbol"] = sym
        cleaned.append(item)
    return cleaned


class GistSyncClient:
    """使用 Python 标准库读写 GitHub 私有 Gist。"""

    def push_rules(
        self,
        *,
        token: str,
        gist_id: str,
        rules: list[dict[str, Any]],
        alert_24h: bool = True,
    ) -> tuple[str, str]:
        """推送脱敏规则至私有 Gist，返回 (gist_id, updated_at_iso)。

        若 gist_id 为空，自动新建一个私有 Gist (public=False)。
        """
        if not token.strip():
            raise ValueError("未配置 GitHub Token（仅需勾选 gist 权限）")

        updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        content_obj = {
            "schema": "trading-cockpit-stops-v1",
            "updated_at": updated_at,
            "alert_24h": bool(alert_24h),
            "rules": sanitize_rules_for_sync(rules),
        }
        content_str = json.dumps(content_obj, ensure_ascii=False, indent=2)

        gid = gist_id.strip()
        if gid:
            resp = _github_request(
                method="PATCH",
                url=f"https://api.github.com/gists/{gid}",
                token=token,
                payload={
                    "description": "Trading Cockpit 24h Stop Monitor Rules (Private)",
                    "files": {GIST_FILENAME: {"content": content_str}},
                },
            )
            return str(resp.get("id") or gid), updated_at

        resp = _github_request(
            method="POST",
            url="https://api.github.com/gists",
            token=token,
            payload={
                "description": "Trading Cockpit 24h Stop Monitor Rules (Private)",
                "public": False,
                "files": {GIST_FILENAME: {"content": content_str}},
            },
        )
        new_id = str(resp.get("id") or "")
        if not new_id:
            raise RuntimeError("创建私有 Gist 成功但未返回 gist_id")
        return new_id, updated_at

    def pull_rules(self, *, token: str, gist_id: str) -> dict[str, Any]:
        """从私有 Gist 拉取最新规则快照。"""
        if not token.strip() or not gist_id.strip():
            raise ValueError("未配置 GitHub Token 或 Gist ID")
        resp = _github_request(
            method="GET",
            url=f"https://api.github.com/gists/{gist_id.strip()}",
            token=token,
        )
        files = resp.get("files") or {}
        file_obj = files.get(GIST_FILENAME)
        if not isinstance(file_obj, dict) or not file_obj.get("content"):
            return {"updated_at": None, "rules": [], "alert_24h": True}
        parsed = json.loads(str(file_obj["content"]))
        if not isinstance(parsed, dict):
            return {"updated_at": None, "rules": [], "alert_24h": True}
        raw_rules = parsed.get("rules")
        return {
            "updated_at": parsed.get("updated_at"),
            "alert_24h": bool(parsed.get("alert_24h", True)),
            "rules": sanitize_rules_for_sync(raw_rules) if isinstance(raw_rules, list) else [],
        }

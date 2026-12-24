"""多通道强通知模块：Bark (iOS 穿透静音响铃) + macOS 本地桌面通知。"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Literal

logger = logging.getLogger(__name__)


def mask_bark_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    trimmed = raw.rstrip("/")
    if "/" not in trimmed:
        if len(trimmed) <= 6:
            return "***"
        return f"{trimmed[:2]}****{trimmed[-2:]}"
    prefix, key = trimmed.rsplit("/", 1)
    if len(key) <= 6:
        return f"{prefix}/***"
    return f"{prefix}/{key[:3]}****{key[-3:]}"


def normalize_bark_push_endpoint(bark_url: str) -> tuple[str, str | None]:
    """将用户粘贴的 Bark URL 规范化为 (push_url, device_key)。

    支持以下常见格式：
    - https://api.day.app/<device_key>
    - https://api.day.app/<device_key>/
    - https://your-bark.example.com/<device_key>
    - 纯 device_key（自动补全 https://api.day.app/push）
    """
    raw = (bark_url or "").strip().rstrip("/")
    if not raw:
        return "", None
    if not raw.startswith(("http://", "https://")):
        return "https://api.day.app/push", raw
    if raw.endswith("/push"):
        return raw, None
    prefix, last_seg = raw.rsplit("/", 1)
    if prefix in ("http:/", "https:/") or not last_seg:
        return raw, None
    return f"{prefix}/push", last_seg


class AlertNotifier:
    """无重型依赖的通知发送器（仅使用 Python 标准库）。"""

    def send_bark(
        self,
        *,
        bark_url: str,
        title: str,
        body: str,
        sound: str = "alarm",
        level: Literal["active", "timeSensitive", "critical"] = "critical",
        group: str = "TradingCockpit",
        timeout: float = 8.0,
    ) -> tuple[bool, str]:
        endpoint, device_key = normalize_bark_push_endpoint(bark_url)
        if not endpoint:
            return False, "未配置 Bark 推送地址"

        payload: dict[str, object] = {
            "title": title,
            "body": body,
            "group": group,
            "sound": sound or "alarm",
            "level": level,
            "isArchive": 1,
        }
        if device_key:
            payload["device_key"] = device_key
        if level == "critical":
            # Bark 关键警报参数：支持穿透静音并以最大音量提醒
            payload["volume"] = 10

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                resp_text = resp.read().decode("utf-8", errors="ignore")
                if 200 <= status < 300:
                    return True, "ok"
                return False, f"HTTP {status}: {resp_text[:120]}"
        except urllib.error.URLError as exc:
            logger.warning("Bark 推送失败: %s", exc)
            return False, f"网络错误: {exc}"
        except Exception as exc:
            logger.warning("Bark 推送异常: %s", exc)
            return False, str(exc)

    def send_macos_desktop(self, *, title: str, body: str) -> tuple[bool, str]:
        if sys.platform != "darwin":
            return False, "非 macOS 环境"
        safe_title = title.replace("\\", "\\\\").replace('"', '\\"')
        safe_body = body.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        script = f'display notification "{safe_body}" with title "{safe_title}" sound name "Sosumi"'
        try:
            subprocess.Popen(
                ["osascript", "-e", script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, "ok"
        except Exception as exc:
            logger.warning("macOS 本地通知失败: %s", exc)
            return False, str(exc)

    def dispatch(
        self,
        *,
        title: str,
        body: str,
        bark_enabled: bool,
        bark_url: str,
        bark_sound: str = "alarm",
        bark_level: Literal["active", "timeSensitive", "critical"] = "critical",
        desktop_enabled: bool = True,
    ) -> tuple[list[str], list[str]]:
        """并行/依次分发至已启用的通道，返回 (成功通道列表, 错误信息列表)。"""
        sent: list[str] = []
        errors: list[str] = []

        effective_bark_url = (
            bark_url
            or os.getenv("COCKPIT_BARK_URL", "")
            or os.getenv("BARK_URL", "")
        ).strip()

        if bark_enabled and effective_bark_url:
            ok, err = self.send_bark(
                bark_url=effective_bark_url,
                title=title,
                body=body,
                sound=bark_sound,
                level=bark_level,
            )
            if ok:
                sent.append("bark")
            else:
                errors.append(f"Bark: {err}")

        if desktop_enabled and sys.platform == "darwin":
            ok, err = self.send_macos_desktop(title=title, body=body)
            if ok:
                sent.append("macos")
            else:
                errors.append(f"macOS: {err}")

        return sent, errors

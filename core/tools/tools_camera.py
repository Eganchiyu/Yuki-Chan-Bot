# core/tools/tools_camera.py
"""宿主机外置摄像头 + 当前电脑桌面抓屏工具。"""
from __future__ import annotations

import base64
from typing import Any

import aiohttp

from config import cfg
from core.toolchain import ToolResult
from utils.logger import get_logger

logger = get_logger("tools")


def _register_private_image(image_store: Any, jpeg_bytes: bytes, source: str) -> dict | None:
    if not image_store or not jpeg_bytes:
        return None
    try:
        idx = image_store.register(jpeg_bytes, url=source, ext=".jpg", master_only=True)
    except TypeError:
        # 兼容极简测试 stub（未声明 master_only 关键字参数时）
        idx = image_store.register(jpeg_bytes, url=source, ext=".jpg")
    return image_store.attachment(idx)


async def capture_frame_tool(context: Any) -> ToolResult:
    """调用宿主机 Bridge 同时抓取外置摄像头画面与当前电脑桌面截图，以纯双图回传模型。"""
    image_store = getattr(context, "image_store", None)
    if image_store is None:
        return ToolResult.failure("图片存储未就绪", "image_store_unavailable", name="capture_frame")

    base_url = str(getattr(cfg.tools, "camera_bridge_url", "http://127.0.0.1:8779") or "").rstrip("/")
    timeout_s = max(2.0, float(getattr(cfg.tools, "camera_timeout", 12.0) or 12.0))
    endpoint = f"{base_url}/capture"

    try:
        timeout = aiohttp.ClientTimeout(total=timeout_s, connect=3.0)
        # 严禁读取系统代理环境变量，避免本机透明代理劫持 127.0.0.1
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
            async with session.get(endpoint) as resp:
                if resp.status >= 500:
                    payload = await resp.json(content_type=None)
                    return ToolResult.failure(
                        f"抓拍失败（camera={payload.get('camera_error') or 'ok'}, "
                        f"screen={payload.get('screen_error') or 'ok'}）",
                        "capture_failed",
                        name="capture_frame",
                    )
                if resp.status != 200:
                    return ToolResult.failure(
                        f"摄像头桥接服务返回 HTTP {resp.status}",
                        "bridge_http_error",
                        name="capture_frame",
                    )
                payload = await resp.json(content_type=None)
    except Exception as exc:
        logger.warning(f"[Camera] 请求宿主机 Bridge 失败 ({endpoint}): {exc}")
        return ToolResult.failure(
            f"连接宿主机摄像头服务失败：{exc}",
            "camera_bridge_unavailable",
            name="capture_frame",
        )

    attachments: list[dict] = []
    for field, source in (("camera_b64", "camera_frame"), ("screen_b64", "desktop_screen")):
        b64_val = payload.get(field) or ""
        if not b64_val:
            continue
        try:
            raw = base64.b64decode(b64_val)
        except Exception as exc:
            logger.warning(f"[Camera] 解码 {field} 失败: {exc}")
            continue
        att = _register_private_image(image_store, raw, source)
        if att:
            attachments.append(att)

    if not attachments:
        return ToolResult.failure(
            f"未获取到任何画面（camera={payload.get('camera_error') or ''}, "
            f"screen={payload.get('screen_error') or ''}）",
            "empty_capture",
            name="capture_frame",
        )

    logger.info(
        f"[Camera] capture_frame 成功: count={len(attachments)} "
        f"elapsed_ms={payload.get('elapsed_ms', 0)} "
        f"cam_err={payload.get('camera_error') or '-'} scr_err={payload.get('screen_error') or '-'}"
    )
    # 仅回传图片引用，不附加额外解说文本
    return ToolResult(
        success=True,
        content="",
        data={
            "screenshots": attachments,
            "image_only": True,
        },
        name="capture_frame",
    )

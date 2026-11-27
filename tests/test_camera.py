"""宿舍外置摄像头 + 电脑桌面抓屏工具（capture_frame）及隐私发图拦截单测。"""
from __future__ import annotations

import base64
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from config import cfg
from core.engine.engine_reply import EngineReplyService
from core.tool_prune import _stub
from core.toolchain import FunctionRegistry, ToolContext, ToolRuntime
from core.tools import TOOL_SPECS, capture_frame_tool, send_qq_file_tool
from deploy import camera_bridge
from modules.vision.image_store import ImageStore
from modules.vision.processor import MemeProcessor


def _make_jpeg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (32, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class _FakeResp:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        return self._payload


class _FakeSession:
    def __init__(self, resp: _FakeResp, record: dict | None = None):
        self._resp = resp
        self._record = record

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def get(self, url: str):
        if self._record is not None:
            self._record["url"] = url
        return self._resp


def test_capture_frame_registered_in_tool_specs():
    reg = FunctionRegistry()
    reg.scan_and_register(TOOL_SPECS)
    spec = reg.get_spec("capture_frame")
    assert spec is not None
    assert spec.handler is capture_frame_tool
    assert spec.parameters.get("properties") == {}


def test_camera_bridge_resolve_excludes_builtin(tmp_path):
    builtin = tmp_path / "usb-Azurewave_HD_Camera_0001-video-index0"
    ext_cam = tmp_path / "usb-HRY_USB_Camera_20191109-video-index0"
    builtin.write_text("", encoding="utf-8")
    ext_cam.write_text("", encoding="utf-8")

    # 指定首选不存在时，按 hint 命中外置摄像头
    found = camera_bridge.resolve_camera_device(
        preferred=str(tmp_path / "missing"),
        id_hint="HRY_USB_Camera",
        by_id_dir=str(tmp_path),
    )
    assert found == str(ext_cam)

    # 仅剩内置摄像头时绝不误选内置镜头
    ext_cam.unlink()
    missing = camera_bridge.resolve_camera_device(
        preferred=str(tmp_path / "missing"),
        id_hint="HRY_USB_Camera",
        by_id_dir=str(tmp_path),
    )
    assert missing is None


def test_camera_bridge_ffmpeg_cmd_rotation():
    cmd_0 = camera_bridge.build_camera_ffmpeg_cmd("/dev/video2", warmup_frames=8, rotate=0)
    assert "-vf" in cmd_0
    vf_0 = cmd_0[cmd_0.index("-vf") + 1]
    assert "select=gte(n\\,8)" in vf_0
    assert "hflip" not in vf_0

    cmd_180 = camera_bridge.build_camera_ffmpeg_cmd("/dev/video2", warmup_frames=4, rotate=180)
    vf_180 = cmd_180[cmd_180.index("-vf") + 1]
    assert "hflip,vflip" in vf_180


@pytest.mark.asyncio
async def test_capture_frame_returns_two_images_without_text(tmp_path):
    store = ImageStore(store_dir=str(tmp_path / "img_store"))
    cam_jpg = _make_jpeg_bytes((220, 40, 40))
    scr_jpg = _make_jpeg_bytes((40, 120, 220))
    fake_payload = {
        "ok": True,
        "camera_b64": base64.b64encode(cam_jpg).decode("ascii"),
        "screen_b64": base64.b64encode(scr_jpg).decode("ascii"),
        "camera_error": "",
        "screen_error": "",
        "elapsed_ms": 420,
    }
    recorded: dict = {}
    ctx = ToolContext(
        chat_id="10086",
        mode="group",
        session=[],
        combined_text="看看桌面",
        runtime=ToolRuntime(sender=SimpleNamespace(), yuki_state=SimpleNamespace(), image_store=store),
    )

    with patch("core.tools.tools_camera.aiohttp.ClientSession", return_value=_FakeSession(_FakeResp(200, fake_payload), recorded)):
        res = await capture_frame_tool(ctx)

    assert res.success is True
    assert res.content == ""
    assert res.data["image_only"] is True
    shots = res.data["screenshots"]
    assert len(shots) == 2
    assert recorded["url"].endswith("/capture")
    # 两张图都打上了 master_only 隐私标记
    for shot in shots:
        assert store.is_master_only(f"[img:{shot['index']}]") is True
        assert store.is_master_only(store.resolve(shot["index"])) is True

    # 验证 ToolHistoryPruner 折叠空 content 的 capture_frame 时保留工具名
    stub = _stub("capture_frame", json.loads(res.to_message_content()))
    assert "capture_frame" in stub


@pytest.mark.asyncio
async def test_engine_attach_tool_screenshots_image_only_and_cleanup(tmp_path, monkeypatch):
    store = ImageStore(store_dir=str(tmp_path / "img_store"))
    cam_idx = store.register(_make_jpeg_bytes((200, 60, 60)), url="camera_frame", master_only=True)
    scr_idx = store.register(_make_jpeg_bytes((60, 60, 200)), url="desktop_screen", master_only=True)
    cam_att = store.attachment(cam_idx)
    scr_att = store.attachment(scr_idx)

    processor = MemeProcessor(image_store=store)
    service = EngineReplyService.__new__(EngineReplyService)
    service.get_image_store = lambda: store
    service.get_meme_processor = lambda: processor

    monkeypatch.setattr(cfg.model, "llm_native_vision_enabled", True)

    tool_msg = {
        "role": "tool",
        "name": "capture_frame",
        "tool_call_id": "call_1",
        "content": json.dumps({
            "success": True,
            "content": "",
            "data": {"screenshots": [cam_att, scr_att], "image_only": True},
            "error": "",
        }, ensure_ascii=False),
    }

    # 先放一条旧的纯图消息和一条普通对话，验证旧纯图会被替换
    tool_messages = [
        {"role": "user", "content": "看看我桌子上有什么"},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,OLD"}}]},
        tool_msg,
    ]
    await service._attach_tool_screenshots([tool_msg], tool_messages)

    # 旧的纯图被移除，末尾追加了一条不含任何文本块的纯双图消息
    assert len(tool_messages) == 3
    img_msg = tool_messages[-1]
    assert img_msg["role"] == "user"
    assert isinstance(img_msg["content"], list)
    assert len(img_msg["content"]) == 2
    assert all(b["type"] == "image_url" for b in img_msg["content"])
    assert not any(b.get("type") == "text" for b in img_msg["content"])
    assert EngineReplyService._is_tool_screenshot_msg(img_msg) is True


@pytest.mark.asyncio
async def test_engine_attach_image_only_fallback_when_no_native_vision(tmp_path, monkeypatch):
    store = ImageStore(store_dir=str(tmp_path / "img_store"))
    cam_idx = store.register(_make_jpeg_bytes((200, 60, 60)), url="camera_frame", master_only=True)
    scr_idx = store.register(_make_jpeg_bytes((60, 60, 200)), url="desktop_screen", master_only=True)

    processor = SimpleNamespace(
        compress_image=MemeProcessor.compress_image,
        understand_bytes=AsyncMock(side_effect=["宿舍桌面上有酸奶", "电脑屏幕开着代码"]),
    )
    service = EngineReplyService.__new__(EngineReplyService)
    service.get_image_store = lambda: store
    service.get_meme_processor = lambda: processor

    monkeypatch.setattr(cfg.model, "llm_native_vision_enabled", False)

    tool_msg = {
        "role": "tool",
        "name": "capture_frame",
        "tool_call_id": "call_2",
        "content": json.dumps({
            "success": True,
            "content": "",
            "data": {"screenshots": [store.attachment(cam_idx), store.attachment(scr_idx)], "image_only": True},
            "error": "",
        }, ensure_ascii=False),
    }
    tool_messages = [tool_msg]
    await service._attach_tool_screenshots([tool_msg], tool_messages)

    assert len(tool_messages) == 2
    assert tool_messages[-1]["role"] == "user"
    assert "宿舍桌面上有酸奶" in tool_messages[-1]["content"]
    assert "电脑屏幕开着代码" in tool_messages[-1]["content"]


@pytest.mark.asyncio
async def test_send_qq_file_privacy_guard_blocks_group_allows_master_private(tmp_path, monkeypatch):
    store = ImageStore(store_dir=str(tmp_path / "img_store"))
    idx = store.register(_make_jpeg_bytes((100, 200, 100)), url="camera_frame", master_only=True)
    abs_path = store.resolve(idx)

    monkeypatch.setattr(cfg.target, "qq", 737337230)
    monkeypatch.setattr(cfg.target, "masters", [])

    sender = SimpleNamespace(
        send=AsyncMock(),
        send_local_image=AsyncMock(),
        send_local_voice=AsyncMock(),
        send_local_file=AsyncMock(),
    )

    # 1. 群聊用 [img:XXX] 发送 -> 硬拦截
    group_ctx = ToolContext(
        chat_id="1057020972",
        mode="group",
        session=[],
        combined_text="",
        runtime=ToolRuntime(sender=sender, yuki_state=SimpleNamespace(), image_store=store),
    )
    r_group_idx = await send_qq_file_tool(group_ctx, f"[img:{idx}]")
    assert r_group_idx.success is False
    assert r_group_idx.error == "privacy_blocked"
    sender.send_local_image.assert_not_awaited()

    # 2. 群聊直接传绝对路径绕过 -> 同样硬拦截
    r_group_path = await send_qq_file_tool(group_ctx, abs_path)
    assert r_group_path.success is False
    assert r_group_path.error == "privacy_blocked"
    sender.send_local_image.assert_not_awaited()

    # 3. 非主人私聊 -> 硬拦截
    stranger_ctx = ToolContext(
        chat_id="999999999",
        mode="private",
        session=[],
        combined_text="",
        runtime=ToolRuntime(sender=sender, yuki_state=SimpleNamespace(), image_store=store),
    )
    r_stranger = await send_qq_file_tool(stranger_ctx, f"[img:{idx}]")
    assert r_stranger.success is False
    assert r_stranger.error == "privacy_blocked"
    sender.send_local_image.assert_not_awaited()

    # 4. 主人私聊 -> 允许发送
    master_ctx = ToolContext(
        chat_id="737337230",
        mode="private",
        session=[],
        combined_text="",
        runtime=ToolRuntime(sender=sender, yuki_state=SimpleNamespace(), image_store=store),
    )
    r_master = await send_qq_file_tool(master_ctx, f"[img:{idx}]")
    assert r_master.success is True
    sender.send_local_image.assert_awaited_once()

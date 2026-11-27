# core/tools/__init__.py
"""工具模块门面：拆分后保持 `core.tools` 旧引用路径与公开名称兼容。"""
from core.focus.domains.art import (
    art_asset_tool,
    art_draw_tool,
    art_finish_tool,
    art_gacha_tool,
    art_start_tool,
)
from core.focus.domains.browser import browser_finish_tool, browser_start_tool
from core.focus.domains.phone import phone_finish_tool, phone_start_tool
from .tools import TOOL_HANDLERS, TOOL_SCHEMAS, TOOL_SPECS
from .tools_browser import browser_action_tool
from .tools_camera import capture_frame_tool
from .tools_diary import search_diary_tool
from .tools_maid import delegate_to_maid_tool, stop_maid_tool
from .tools_media import download_file_tool, generate_image_tool
from .tools_message import poke_tool, send_master_private_tool, send_qq_file_tool
from .tools_notebook import update_notebook_tool
from .tools_phone import phone_action_tool
from .tools_phone_macro import phone_macro_tool
from .tools_rich import parse_rich_message_tool
from .tools_skip import skip_reply_tool
from .tools_snapshot import capture_group_snapshot_tool, search_group_snapshots_tool

__all__ = [
    "TOOL_SPECS",
    "TOOL_SCHEMAS",
    "TOOL_HANDLERS",
    "search_diary_tool",
    "delegate_to_maid_tool",
    "stop_maid_tool",
    "download_file_tool",
    "generate_image_tool",
    "art_start_tool",
    "art_draw_tool",
    "art_gacha_tool",
    "art_asset_tool",
    "art_finish_tool",
    "poke_tool",
    "send_master_private_tool",
    "send_qq_file_tool",
    "update_notebook_tool",
    "phone_start_tool",
    "phone_action_tool",
    "phone_macro_tool",
    "phone_finish_tool",
    "browser_start_tool",
    "browser_action_tool",
    "browser_finish_tool",
    "capture_frame_tool",
    "parse_rich_message_tool",
    "skip_reply_tool",
    "capture_group_snapshot_tool",
    "search_group_snapshots_tool",
]

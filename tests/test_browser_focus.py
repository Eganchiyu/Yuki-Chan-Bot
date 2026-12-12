"""浏览器聚焦模式 (browser) 单元测试（全离线模拟 CDP 与 DOM 快照）。"""
from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from core.browser_driver import BrowserUnavailableError, normalize_url
from core.browser_tree import (
    annotate_browser_screenshot,
    assess_visual_clarity,
    build_browser_tree,
    format_browser_tree,
)
from core.focus import ToolView, focus_manager
from core.focus.domains.browser import BROWSER, browser_finish_tool, browser_start_tool
from core.toolchain import FunctionRegistry, ToolContext, ToolRuntime
from core.tools import TOOL_SPECS
from core.tools import tools_browser
from core.tools.tools_browser import _LAST_BROWSER_TREES, browser_action_tool


class _MemImageStore:
    def __init__(self) -> None:
        self.items: dict[int, bytes] = {}
        self._seq = 0

    def register(self, data: bytes, url: str = "", ext: str = ".jpg") -> int:
        self._seq += 1
        self.items[self._seq] = data
        return self._seq

    def attachment(self, index: int) -> dict:
        return {"index": index, "path": f"/tmp/fake_{index}.jpg"}


def _make_png_bytes(width: int = 1920, height: int = 1080) -> bytes:
    img = Image.new("RGB", (width, height), color=(32, 24, 44))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_ctx(chat_id: str = "c_browser", image_store=None) -> ToolContext:
    runtime = ToolRuntime(
        sender=SimpleNamespace(),
        yuki_state=SimpleNamespace(),
        image_store=image_store,
    )
    return ToolContext(
        chat_id=chat_id,
        mode="group",
        session=[],
        combined_text="",
        runtime=runtime,
        metadata={},
    )


@pytest.fixture(autouse=True)
def _clean_browser_state():
    focus_manager._states.clear()
    _LAST_BROWSER_TREES.clear()
    yield
    focus_manager._states.clear()
    _LAST_BROWSER_TREES.clear()


def test_default_and_focus_views_registered():
    reg = FunctionRegistry()
    reg.scan_and_register(TOOL_SPECS)

    default_view = ToolView.resolve(reg, focus_manager, "c_browser")
    assert "browser_start" in default_view.visible
    assert "browser_action" not in default_view.visible
    assert "browser_finish" not in default_view.visible

    focus_manager.enter("c_browser", BROWSER.name, goal="逛网站")
    focused_view = ToolView.resolve(reg, focus_manager, "c_browser")
    assert "browser_start" not in focused_view.visible
    assert {"browser_action", "browser_finish"} <= focused_view.visible


def test_normalize_url_rules():
    assert normalize_url("www.bilibili.com/toy/HENTI/index.html") == "https://www.bilibili.com/toy/HENTI/index.html"
    assert normalize_url("localhost:8777") == "https://localhost:8777"
    assert normalize_url("http://127.0.0.1:8777") == "http://127.0.0.1:8777"
    assert normalize_url("about:blank") == "about:blank"
    with pytest.raises(ValueError):
        normalize_url("file:///etc/passwd")
    with pytest.raises(ValueError):
        normalize_url("javascript:alert(1)")


def test_tree_ranks_large_main_controls_first_and_caps_at_24_with_bar_quota():
    """主视觉大控件排前、按比例注入 Bar 重要控件、严格 ≤ 24、且跨 iframe 坐标正确偏移。"""
    main_controls = []
    # 25 个主区小链接（干扰项）
    for i in range(25):
        y = 100 + i * 22
        main_controls.append({
            "kind": "链接",
            "tag": "a",
            "role": "link",
            "label": f"普通条目{i}",
            "state": {},
            "region": "main",
            "bounds": [40, y, 160, y + 18],
            "is_primary": False,
            "has_graphic": False,
        })
    # 1 个大号主 CTA 按钮（在 iframe 内，应成为 #1）
    main_controls.append({
        "kind": "按钮",
        "tag": "button",
        "role": "button",
        "label": "开始测试 15 题",
        "state": {},
        "region": "main",
        "bounds": [200, 320, 560, 400],
        "is_primary": True,
        "has_graphic": False,
    })

    bar_controls = [
        {
            "kind": "按钮",
            "tag": "button",
            "role": "button",
            "label": "关注",
            "state": {},
            "region": "bar",
            "bounds": [1210, 200, 1260, 240],
            "is_primary": False,
            "has_graphic": True,
        },
        {
            "kind": "输入",
            "tag": "input",
            "role": "searchbox",
            "label": "搜索",
            "state": {"placeholder": "搜索内容"},
            "region": "bar",
            "bounds": [300, 10, 600, 44],
            "is_primary": False,
            "has_graphic": False,
        },
    ] + [
        {
            "kind": "链接",
            "tag": "a",
            "role": "link",
            "label": f"页脚条款{j}",
            "state": {},
            "region": "bar",
            "bounds": [100 + j * 80, 690, 170 + j * 80, 712],
            "is_primary": False,
            "has_graphic": False,
        }
        for j in range(6)
    ]

    frames = [
        {
            "_is_root": True,
            "_offset_x": 0.0,
            "_offset_y": 0.0,
            "title": "HENTI 测试shell",
            "url": "https://www.bilibili.com/toy/HENTI/index.html",
            "viewport": [1280, 720],
            "scroll": {"pct_y": 0, "can_down": False, "can_up": False},
            "has_modal": False,
            "interactive_canvas_ratio": 0.0,
            "controls": bar_controls,
            "text_blocks": [],
        },
        {
            "_is_root": False,
            "_offset_x": 6.0,
            "_offset_y": 6.0,
            "title": "HENTI inner",
            "url": "https://www.bilibilitoy.com/toy/HENTI/index.html",
            "viewport": [1204, 708],
            "scroll": {"pct_y": 0, "can_down": False, "can_up": False},
            "has_modal": False,
            "interactive_canvas_ratio": 0.0,
            "controls": main_controls,
            "text_blocks": [
                {"text": "穿越之后，你会成为谁？", "level": 1, "region": "main", "x": 120, "y": 140},
                # 与按钮文案完全重复的文本应自动剥离
                {"text": "开始测试 15 题", "level": 0, "region": "main", "x": 210, "y": 330},
            ],
        },
    ]

    tree = build_browser_tree(frames, max_nodes=24, bar_quota=5)
    nodes = tree["nodes"]
    assert len(nodes) == 24
    # 验证降序编号：#1 必为最大最核心的主按钮或搜索框，且大按钮坐标叠加了 iframe offset (+6,+6)
    top_labels = [n["label"] for n in nodes[:3]]
    assert "开始测试 15 题" in top_labels
    cta = next(n for n in nodes if n["label"] == "开始测试 15 题")
    assert cta["bounds"] == (206, 326, 566, 406)

    # Bar 重要控件按比例保留在 24 个之内，且重要项（搜索/关注）排在页脚条款前
    bar_in_tree = [n for n in nodes if n["region"] == "bar"]
    assert 2 <= len(bar_in_tree) <= 5
    bar_labels = [n["label"] for n in bar_in_tree]
    assert "搜索" in bar_labels and "关注" in bar_labels

    # 页面文本去重：保留 H1，剥离与按钮重复的文字
    assert any("[H1] 穿越之后，你会成为谁？" in line for line in tree["text_lines"])
    assert not any("开始测试 15 题" in line for line in tree["text_lines"])


def test_modal_controls_jump_to_top():
    frames = [{
        "_is_root": True,
        "_offset_x": 0.0,
        "_offset_y": 0.0,
        "title": "Demo",
        "url": "https://example.com",
        "viewport": [1280, 720],
        "scroll": {"pct_y": 0},
        "has_modal": True,
        "interactive_canvas_ratio": 0.0,
        "controls": [
            {"kind": "按钮", "tag": "button", "role": "button", "label": "后台按钮", "region": "main", "bounds": [100, 100, 400, 200]},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "确认进入", "region": "modal", "bounds": [500, 400, 620, 444]},
        ],
        "text_blocks": [
            {"text": "首次测试提示说明", "level": 0, "region": "modal", "x": 450, "y": 300},
        ],
    }]
    tree = build_browser_tree(frames)
    assert tree["nodes"][0]["label"] == "确认进入"
    assert tree["nodes"][0]["index"] == 1
    assert "[弹窗] 首次测试提示说明" in tree["text_lines"]


def test_clarity_assessment_and_large_badge_annotation():
    clear_tree = {
        "interactive_canvas_ratio": 0.0,
        "nodes": [
            {"index": 1, "kind": "按钮", "label": "开始", "region": "main", "bounds": (100, 100, 300, 160)},
            {"index": 2, "kind": "按钮", "label": "设置", "region": "main", "bounds": (100, 180, 300, 240)},
            {"index": 3, "kind": "链接", "label": "记录", "region": "bar", "bounds": (100, 20, 200, 50)},
        ],
        "size": (1280, 720),
    }
    assert assess_visual_clarity(clear_tree, is_entry=True) == (False, "first_screen")
    assert assess_visual_clarity(clear_tree, is_entry=False) == (True, "clear")

    canvas_tree = {**clear_tree, "interactive_canvas_ratio": 0.52}
    assert assess_visual_clarity(canvas_tree, is_entry=False) == (False, "interactive_canvas")

    png = _make_png_bytes(1920, 1080)
    jpeg_720 = annotate_browser_screenshot(png, clear_tree, high_res=False)
    assert jpeg_720 is not None
    im = Image.open(io.BytesIO(jpeg_720))
    assert im.width == 1280 and im.height == 720

    jpeg_high = annotate_browser_screenshot(png, clear_tree, high_res=True)
    assert jpeg_high is not None
    im_hi = Image.open(io.BytesIO(jpeg_high))
    assert im_hi.width == 1600


async def test_browser_start_aborted_rolls_back_when_cdp_unavailable(monkeypatch):
    monkeypatch.setattr(
        tools_browser.driver,
        "ensure_connected",
        AsyncMock(side_effect=BrowserUnavailableError("未开启 9222")),
    )
    # browser_start 也导入了 driver
    from core.focus.domains import browser as browser_domain
    monkeypatch.setattr(
        browser_domain.driver,
        "ensure_connected",
        AsyncMock(side_effect=BrowserUnavailableError("未开启 9222")),
    )
    res = await browser_start_tool(_make_ctx("c_abort"), goal="看看网页")
    assert res.success is False
    assert res.data.get("focus") == "aborted"
    assert focus_manager.is_focused("c_abort") is False


async def test_browser_start_and_action_skip_shot_when_clear_or_take_high_on_demand(monkeypatch):
    store = _MemImageStore()
    fake_frames = [{
        "_is_root": True,
        "_offset_x": 0.0,
        "_offset_y": 0.0,
        "title": "HENTI",
        "url": "https://www.bilibili.com/toy/HENTI/index.html",
        "viewport": [1280, 720],
        "scroll": {"pct_y": 0, "can_down": False, "can_up": False},
        "has_modal": False,
        "interactive_canvas_ratio": 0.0,
        "controls": [
            {"kind": "按钮", "tag": "button", "role": "button", "label": "开始测试 15 题", "region": "main", "bounds": [100, 300, 420, 360], "is_primary": True},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "精准测试 30 题", "region": "main", "bounds": [100, 380, 420, 440]},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "测试记录", "region": "main", "bounds": [100, 460, 420, 520]},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "点赞", "region": "bar", "bounds": [1216, 200, 1270, 240]},
        ],
        "text_blocks": [{"text": "穿越之后，你会成为谁？", "level": 1, "region": "main", "x": 100, "y": 140}],
    }]
    png = _make_png_bytes(1280, 720)

    monkeypatch.setattr(tools_browser.driver, "ensure_connected", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(tools_browser.driver, "navigate", AsyncMock(return_value={"settled": True}))
    monkeypatch.setattr(tools_browser.driver, "wait_until_stable", AsyncMock(return_value={"settled": True}))
    monkeypatch.setattr(tools_browser.driver, "collect_frames_snapshot", AsyncMock(return_value=fake_frames))
    monkeypatch.setattr(tools_browser.driver, "capture_screenshot", AsyncMock(return_value=png))
    click_mock = AsyncMock()
    monkeypatch.setattr(tools_browser.driver, "click_at", click_mock)

    ctx = _make_ctx("c_run", image_store=store)
    start_res = await browser_start_tool(ctx, goal="测测 HENTI", url="https://www.bilibili.com/toy/HENTI/index.html")
    assert start_res.success is True
    assert focus_manager.is_focused("c_run", "browser") is True
    # 首屏必附一张 720p 截图
    assert start_res.data["screenshot"] is not None
    assert "开始测试 15 题" in start_res.content

    # 控件明确时：click #1 后自动跳过截图（不增加 store 截图数量）
    before_shots = len(store.items)
    click_res = await browser_action_tool(ctx, action="click", target="#1", note="点开始测试")
    assert click_res.success is True
    click_mock.assert_awaited_once_with(260, 330)
    assert click_res.data["screenshot"] is None
    assert len(store.items) == before_shots
    assert "已省去截图" in click_res.content

    # AI 主动调用截图（action="screenshot" -> 高清图）
    shot_res = await browser_action_tool(ctx, action="screenshot", note="看一眼画面细节")
    assert shot_res.success is True
    assert shot_res.data["screenshot"] is not None
    assert len(store.items) == before_shots + 1

    # 退出聚焦
    fin_res = await browser_finish_tool(ctx, summary="试玩了 B 站 HENTI 性格测试")
    assert fin_res.success is True
    assert focus_manager.is_focused("c_run") is False


async def test_switch_tab_handles_plain_text_activate_and_scroll_fallback(monkeypatch):
    """验证 /json/activate 返回纯文本不会误报 JSON 错误，且 mouseWheel 超时时自动降级 DOM scrollBy。"""
    from core.browser_driver import BrowserDriver

    drv = BrowserDriver()
    fake_tabs = [
        {"id": "t1", "type": "page", "title": "首页", "url": "https://a.com", "webSocketDebuggerUrl": "ws://x/1"},
        {"id": "t2", "type": "page", "title": "Bilibili", "url": "https://www.bilibili.com", "webSocketDebuggerUrl": "ws://x/2"},
    ]

    async def fake_http_req(path, *, method="GET", timeout=3.0):
        if path == "/json/list":
            import json
            return json.dumps(fake_tabs)
        if path.startswith("/json/activate/"):
            return "Target activated"
        return ""

    calls = []

    class FakeCdp:
        connected = True
        _nav_seq = 0
        _child_sessions = {}
        _visible_child_sids = set()

        async def call(self, method, params=None, *, session_id=None, timeout=10.0):
            calls.append((method, params))
            if method == "Input.dispatchMouseEvent" and (params or {}).get("type") == "mouseWheel":
                raise TimeoutError("wheel stalled")
            if method == "Runtime.evaluate":
                expr = (params or {}).get("expression") or ""
                if "innerWidth" in expr:
                    return {"result": {"value": {"w": 1280, "h": 720}}}
                if "scrollBy" in expr:
                    return {"result": {"value": True}}
            return {}

    fake_cdp = FakeCdp()
    monkeypatch.setattr(drv, "_http_request", fake_http_req)
    monkeypatch.setattr(drv, "_attach_target", AsyncMock())
    monkeypatch.setattr(drv, "ensure_connected", AsyncMock(return_value=fake_cdp))
    monkeypatch.setattr(drv, "wait_until_stable", AsyncMock(return_value={"settled": True}))

    drv._cdp = fake_cdp
    switched = await drv.switch_tab("2")
    assert switched["id"] == "t2"

    await drv.scroll("down")
    assert any(m == "Runtime.evaluate" and "scrollBy" in (p or {}).get("expression", "") for m, p in calls)



def test_build_ax_snapshot_and_diagnostic_headers():
    """验证原生 AXTree 压缩剪枝、e1/e2 语义句柄分配，以及标签页与失败网络请求诊断头渲染。"""
    from core.browser_tree import build_ax_snapshot

    raw_ax = [
        {"nodeId": "1", "role": {"value": "RootWebArea"}, "name": {"value": "Demo"}, "childIds": ["2", "3"]},
        {"nodeId": "2", "role": {"value": "generic"}, "childIds": ["4", "5"]},
        {"nodeId": "3", "role": {"value": "navigation"}, "name": {"value": "顶栏"}, "childIds": ["6"]},
        {"nodeId": "4", "role": {"value": "heading"}, "name": {"value": "文章标题"}, "properties": [{"name": "level", "value": {"value": 1}}]},
        {"nodeId": "5", "role": {"value": "searchbox"}, "name": {"value": "搜索词条"}, "backendDOMNodeId": 101},
        {"nodeId": "6", "role": {"value": "link"}, "name": {"value": "首页"}, "backendDOMNodeId": 102, "childIds": ["7"]},
        # 已有 name 的 link 内部 StaticText 应跳过，避免重复占 Token
        {"nodeId": "7", "role": {"value": "StaticText"}, "name": {"value": "首页"}},
    ]
    ax_lines, ax_refs = build_ax_snapshot(raw_ax)
    assert "e1" in ax_refs and ax_refs["e1"]["backend_node_id"] == 101
    assert "e2" in ax_refs and ax_refs["e2"]["backend_node_id"] == 102
    rendered_ax = "\n".join(ax_lines)
    assert '- h1 "文章标题"' in rendered_ax
    assert '- searchbox "搜索词条" [e1]' in rendered_ax
    assert '- link "首页" [e2]' in rendered_ax
    assert 'text "首页"' not in rendered_ax

    tree = {
        "title": "Hacker News",
        "url": "https://news.ycombinator.com/",
        "size": (1280, 720),
        "scroll": {"pct_y": 0},
        "nodes": [],
        "text_lines": [],
        "tabs": [
            {"index": 1, "active": False, "title": "Wiki", "url": "https://en.wikipedia.org"},
            {"index": 2, "active": True, "title": "Hacker News", "url": "https://news.ycombinator.com/"},
        ],
        "failed_requests": [
            {"method": "GET", "url": "https://news.ycombinator.com/", "status": 503, "reason": "Service Unavailable"},
        ],
        "ax_lines": ax_lines,
        "ax_refs": ax_refs,
    }
    out = format_browser_tree(tree)
    assert "[标签页]" in out and "*当前* Hacker News" in out
    assert "[失败网络请求]" in out and "HTTP 503" in out
    assert "[无障碍结构树" in out and "[e1]" in out


async def test_batch_steps_chain_executes_once_and_extracts(monkeypatch):
    """验证 steps 操作链中间步免稳定等待、链尾只做一次快照，并正确返回 extract 结构化结果。"""
    fake_frames = [{
        "_is_root": True,
        "_offset_x": 0.0,
        "_offset_y": 0.0,
        "title": "搜索结果",
        "url": "https://example.com/search?q=cdp",
        "viewport": [1280, 720],
        "scroll": {"pct_y": 0, "can_down": True, "can_up": False},
        "has_modal": False,
        "interactive_canvas_ratio": 0.0,
        "controls": [
            {"kind": "链接", "tag": "a", "role": "link", "label": "结果1", "region": "main", "bounds": [40, 100, 300, 130]},
            {"kind": "链接", "tag": "a", "role": "link", "label": "结果2", "region": "main", "bounds": [40, 140, 300, 170]},
            {"kind": "链接", "tag": "a", "role": "link", "label": "结果3", "region": "main", "bounds": [40, 180, 300, 210]},
        ],
        "text_blocks": [],
    }]
    nav_mock = AsyncMock(return_value={"settled": True})
    wait_for_mock = AsyncMock(return_value="input[name=q]")
    resolve_css_mock = AsyncMock(return_value=(320, 48, "搜索框"))
    input_mock = AsyncMock()
    press_mock = AsyncMock()
    extract_mock = AsyncMock(return_value=["条目A", "条目B"])
    snap_mock = AsyncMock(return_value=fake_frames)

    monkeypatch.setattr(tools_browser.driver, "ensure_connected", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(tools_browser.driver, "navigate", nav_mock)
    monkeypatch.setattr(tools_browser.driver, "wait_for", wait_for_mock)
    monkeypatch.setattr(tools_browser.driver, "resolve_selector_point", resolve_css_mock)
    monkeypatch.setattr(tools_browser.driver, "input_text", input_mock)
    monkeypatch.setattr(tools_browser.driver, "press_key", press_mock)
    monkeypatch.setattr(tools_browser.driver, "extract_structured", extract_mock)
    monkeypatch.setattr(tools_browser.driver, "collect_frames_snapshot", snap_mock)
    monkeypatch.setattr(tools_browser.driver, "collect_ax_tree", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_browser.driver, "list_tabs", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_browser.driver, "consume_failed_requests", lambda: [])

    ctx = _make_ctx("c_batch")
    res = await browser_action_tool(
        ctx,
        steps=[
            {"action": "open", "url": "https://example.com"},
            {"action": "wait_for", "selector": "input[name=q]"},
            {"action": "input", "target": "css:input[name=q]", "text": "cdp"},
            {"action": "press", "key": "Enter"},
            {"action": "extract", "selector": "h2", "as": "titles", "limit": 5},
        ],
        intention="打开并搜索提取标题",
    )
    assert res.success is True
    assert res.data["action"] == "batch"
    assert res.data["extracted"] == {"titles": ["条目A", "条目B"]}
    # 中间步均传 wait_stable=False，且全链只在末尾采 1 次帧快照
    nav_mock.assert_awaited_once_with("https://example.com", wait_stable=False)
    input_mock.assert_awaited_once_with("cdp", x=320, y=48, clear=False, wait_stable=False)
    press_mock.assert_awaited_once_with("Enter", wait_stable=False)
    assert snap_mock.await_count == 1
    assert "[提取结果]" in res.content and "条目A" in res.content


async def test_batch_steps_fail_fast_returns_live_snapshot(monkeypatch):
    """验证操作链中途失败立即停止后续步骤，并仍带回当前页面快照与失败原因。"""
    from core.browser_driver import BrowserActionError

    fake_frames = [{
        "_is_root": True, "_offset_x": 0.0, "_offset_y": 0.0,
        "title": "503 Page", "url": "https://example.com", "viewport": [1280, 720],
        "scroll": {"pct_y": 0}, "has_modal": False, "interactive_canvas_ratio": 0.0,
        "controls": [
            {"kind": "链接", "tag": "a", "role": "link", "label": "reload", "region": "main", "bounds": [40, 100, 120, 130]},
            {"kind": "链接", "tag": "a", "role": "link", "label": "home", "region": "main", "bounds": [40, 140, 120, 170]},
            {"kind": "链接", "tag": "a", "role": "link", "label": "help", "region": "main", "bounds": [40, 180, 120, 210]},
        ],
        "text_blocks": [],
    }]
    nav_mock = AsyncMock(return_value={"settled": True})
    wait_for_mock = AsyncMock(side_effect=BrowserActionError("等待超时：未出现 selector=tr.athing"))
    extract_mock = AsyncMock()

    monkeypatch.setattr(tools_browser.driver, "ensure_connected", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(tools_browser.driver, "navigate", nav_mock)
    monkeypatch.setattr(tools_browser.driver, "wait_for", wait_for_mock)
    monkeypatch.setattr(tools_browser.driver, "extract_structured", extract_mock)
    monkeypatch.setattr(tools_browser.driver, "collect_frames_snapshot", AsyncMock(return_value=fake_frames))
    monkeypatch.setattr(tools_browser.driver, "collect_ax_tree", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_browser.driver, "list_tabs", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        tools_browser.driver,
        "consume_failed_requests",
        lambda: [{"method": "GET", "url": "https://example.com", "status": 503, "reason": "Service Unavailable"}],
    )

    ctx = _make_ctx("c_failfast")
    res = await browser_action_tool(
        ctx,
        steps=[
            {"action": "open", "url": "https://example.com"},
            {"action": "wait_for", "selector": "tr.athing"},
            {"action": "extract", "selector": "tr.athing"},
        ],
    )
    assert res.success is False
    assert res.error == "batch_step_failed"
    assert extract_mock.await_count == 0
    assert "第 2/3 步" in res.content
    assert "HTTP 503" in res.content and "reload" in res.content


async def test_ax_ref_click_and_cdp_failed_request_tracking(monkeypatch):
    """验证 target='e1' / 'ref=e1' 通过 backendDOMNodeId 精准解析，以及 CdpSession 失败请求捕获。"""
    from core.browser_driver import CdpSession

    sess = CdpSession("ws://fake")
    sess._handle_event({
        "method": "Network.requestWillBeSent",
        "params": {"requestId": "r1", "type": "Document", "request": {"url": "https://hn.test/", "method": "GET"}},
    })
    sess._handle_event({
        "method": "Network.responseReceived",
        "params": {"requestId": "r1", "type": "Document", "response": {"url": "https://hn.test/", "status": 503, "statusText": "Slow Down"}},
    })
    failed = sess.consume_failed_requests()
    assert len(failed) == 1 and failed[0]["status"] == 503
    assert sess.consume_failed_requests() == []

    # 预置缓存中的 ax_refs，测试 target="ref=e1" 点击
    _LAST_BROWSER_TREES["c_ax"] = {
        "nodes": [],
        "ax_refs": {"e1": {"backend_node_id": 777, "role": "button", "name": "提交"}},
    }
    resolve_bn_mock = AsyncMock(return_value=(400, 300, "提交"))
    click_mock = AsyncMock()
    monkeypatch.setattr(tools_browser.driver, "ensure_connected", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(tools_browser.driver, "resolve_backend_node_point", resolve_bn_mock)
    monkeypatch.setattr(tools_browser.driver, "click_at", click_mock)
    monkeypatch.setattr(tools_browser.driver, "collect_frames_snapshot", AsyncMock(return_value=[{
        "_is_root": True, "_offset_x": 0.0, "_offset_y": 0.0,
        "title": "OK", "url": "https://ok.test", "viewport": [1280, 720],
        "scroll": {"pct_y": 0}, "has_modal": False, "interactive_canvas_ratio": 0.0,
        "controls": [
            {"kind": "按钮", "tag": "button", "role": "button", "label": "A", "region": "main", "bounds": [10, 10, 80, 40]},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "B", "region": "main", "bounds": [10, 50, 80, 80]},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "C", "region": "main", "bounds": [10, 90, 80, 120]},
        ],
        "text_blocks": [],
    }]))
    monkeypatch.setattr(tools_browser.driver, "collect_ax_tree", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_browser.driver, "list_tabs", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_browser.driver, "consume_failed_requests", lambda: [])

    res = await browser_action_tool(_make_ctx("c_ax"), action="click", target="ref=e1")
    assert res.success is True
    resolve_bn_mock.assert_awaited_once_with(777)
    click_mock.assert_awaited_once_with(400, 300)


async def test_same_page_batch_clicks_recompute_live_coords_after_auto_scroll(monkeypatch):
    """模拟 16personalities 连选多题：点完第 1 题页面自动下滑后，后续 #N 与 eN 均实时重算最新坐标而不点歪。"""
    _LAST_BROWSER_TREES["c_quiz"] = {
        "nodes": [
            {"index": 1, "kind": "按钮", "label": "第1题同意", "cx": 400, "cy": 200, "is_root": True, "dom_ref_idx": 0},
            {"index": 2, "kind": "按钮", "label": "第3题同意", "cx": 600, "cy": 530, "is_root": True, "dom_ref_idx": 1},
        ],
        "ax_refs": {
            "e2": {"backend_node_id": 202, "role": "radio", "name": "第2题同意"},
        },
    }

    # 模拟页面下滑 220px 后，活 DOM 引用与 backendNodeId 实时返回的新坐标
    async def fake_resolve_dom_ref(idx: int):
        if idx == 0:
            return (400, 200, "第1题同意")
        if idx == 1:
            return (600, 310, "第3题同意")  # 原快照 530 -> 实时重算 310
        return None

    async def fake_resolve_backend(bid: int):
        assert bid == 202
        return (500, 260, "第2题同意")

    clicked_points: list[tuple[int, int]] = []

    async def fake_click_at(x, y, *, button="left", click_count=1, wait_stable=True):
        clicked_points.append((int(x), int(y)))
        return False  # 同页答题未发生文档跳转

    monkeypatch.setattr(tools_browser.driver, "ensure_connected", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(tools_browser.driver, "resolve_dom_ref_point", fake_resolve_dom_ref)
    monkeypatch.setattr(tools_browser.driver, "resolve_backend_node_point", fake_resolve_backend)
    monkeypatch.setattr(tools_browser.driver, "click_at", fake_click_at)
    monkeypatch.setattr(tools_browser.driver, "collect_frames_snapshot", AsyncMock(return_value=[{
        "_is_root": True, "_offset_x": 0.0, "_offset_y": 0.0,
        "title": "16P", "url": "https://www.16personalities.com/ch", "viewport": [1280, 720],
        "scroll": {"pct_y": 30}, "has_modal": False, "interactive_canvas_ratio": 0.0,
        "controls": [
            {"kind": "按钮", "tag": "button", "role": "button", "label": "下一页", "region": "main", "bounds": [500, 600, 700, 650]},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "A", "region": "main", "bounds": [10, 10, 80, 40]},
            {"kind": "按钮", "tag": "button", "role": "button", "label": "B", "region": "main", "bounds": [10, 50, 80, 80]},
        ],
        "text_blocks": [],
    }]))
    monkeypatch.setattr(tools_browser.driver, "collect_ax_tree", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_browser.driver, "list_tabs", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_browser.driver, "consume_failed_requests", lambda: [])

    res = await browser_action_tool(
        _make_ctx("c_quiz"),
        steps=[
            {"action": "click", "target": "#1"},
            {"action": "click", "target": "e2"},
            {"action": "click", "target": "#2"},
        ],
        step_delay=0.0,
    )
    assert res.success is True
    assert clicked_points == [(400, 200), (500, 260), (600, 310)]

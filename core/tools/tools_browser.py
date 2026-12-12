# core/tools/tools_browser.py
"""浏览器操作工具：通过 CDP 控制宿主机 Chrome，支持声明式操作链、双模无障碍/主视觉 HUD、诊断头与按需 720p 截图标注。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any

from core.browser_driver import (
    BROWSER_LOCK,
    BrowserActionError,
    BrowserUnavailableError,
    driver,
)
from core.browser_tree import (
    VIEWPORT_PROBE_JS,
    annotate_browser_screenshot,
    assess_visual_clarity,
    build_ax_snapshot,
    build_browser_tree,
    format_browser_tree,
)
from core.focus.manager import focus_manager
from core.toolchain import ToolResult
from utils import BASE_DIR
from utils.logger import get_logger

logger = get_logger("tools")

_SCREENSHOT_DIR = os.path.join(os.path.abspath(BASE_DIR), "temp", "browser_shots")
_LAST_BROWSER_TREES: dict[str, dict[str, Any]] = {}
_MAX_BATCH_STEPS = 15
_DEFAULT_STEP_DELAY = 0.25
_NO_DELAY_AFTER_ACTS = frozenset({"wait", "等待", "wait_for", "等待元素", "wait_selector", "extract", "提取", "抓取", "inspect", "查看", "看看", "tabs", "list_tabs", "标签页"})
_AX_REF_RE = re.compile(r"^(?:ref=)?(e\d+)$", re.IGNORECASE)


def _browser_stub(payload: dict) -> str:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    action = data.get("action")
    if action:
        steps = data.get("steps") or []
        step_str = f" ({' / '.join(str(s) for s in steps[:3])})" if steps else ""
        return f"browser_action {action}{step_str}"
    return str(payload.get("content") or "").replace("\n", " ")


def _index_of(target: Any) -> int | None:
    raw = str(target or "").lstrip("#").strip()
    return int(raw) if raw.isdigit() else None


def _parse_coords(target: Any) -> tuple[int, int] | None:
    if isinstance(target, str) and "," in target:
        parts = [p.strip() for p in target.split(",", 1)]
        try:
            return int(float(parts[0])), int(float(parts[1]))
        except ValueError:
            return None
    return None


def _parse_css_selector(target: Any) -> str | None:
    if not isinstance(target, str):
        return None
    raw = target.strip()
    for prefix in ("css:", "selector:"):
        if raw.lower().startswith(prefix):
            sel = raw[len(prefix):].strip()
            if sel:
                return sel
    return None


def _parse_ax_ref(target: Any) -> str | None:
    if not isinstance(target, str):
        return None
    m = _AX_REF_RE.match(target.strip())
    return m.group(1).lower() if m else None


def _resolve_point(target: Any, tree: dict[str, Any]) -> tuple[int, int, str]:
    coords = _parse_coords(target)
    if coords is not None:
        return coords[0], coords[1], f"@({coords[0]},{coords[1]})"
    idx = _index_of(target)
    if idx is None:
        raise ValueError("target 需要控件编号（如 #1）、无障碍句柄（如 e3）、CSS选择器（如 css:#search）或坐标 \"x,y\"")
    node = next((n for n in (tree.get("nodes") or []) if n.get("index") == idx), None)
    if node is None:
        raise BrowserActionError(f"当前视口没有 [#{idx}] 这个控件，请先 inspect 看看最新界面。")
    label = (node.get("label") or "")[:20] or "控件"
    return int(node["cx"]), int(node["cy"]), f"#{idx}({label})"


async def _resolve_target_point(
    target: Any,
    last_tree: dict[str, Any] | None,
) -> tuple[int, int, str, dict[str, Any] | None]:
    """统一解析 4 种目标定位：css:选择器 / 无障碍句柄 eN / Top24 编号 #N / 坐标 x,y。"""
    css_sel = _parse_css_selector(target)
    if css_sel is not None:
        px, py, label = await driver.resolve_selector_point(css_sel)
        return px, py, f"css:{css_sel[:20]}({label[:16]})", last_tree

    ax_ref = _parse_ax_ref(target)
    if ax_ref is not None:
        ax_refs = (last_tree or {}).get("ax_refs") or {}
        meta = ax_refs.get(ax_ref)
        if not meta or not meta.get("backend_node_id"):
            raise BrowserActionError(
                f"当前界面没有无障碍句柄 [{ax_ref}]（可能页面已刷新或跳页），请用最新句柄或 css:选择器。"
            )
        px, py, label = await driver.resolve_backend_node_point(int(meta["backend_node_id"]))
        disp = label or meta.get("name") or ax_ref
        return px, py, f"{ax_ref}({disp[:18]})", last_tree

    coords = _parse_coords(target)
    if coords is not None:
        return coords[0], coords[1], f"@({coords[0]},{coords[1]})", last_tree

    tree = last_tree
    if not tree:
        frames = await driver.collect_frames_snapshot(VIEWPORT_PROBE_JS)
        tree = build_browser_tree(frames)
    idx = _index_of(target)
    if idx is not None:
        node = next((n for n in (tree.get("nodes") or []) if n.get("index") == idx), None)
        if node is not None and node.get("is_root") and node.get("dom_ref_idx") is not None:
            try:
                live = await driver.resolve_dom_ref_point(int(node["dom_ref_idx"]))
                if live is not None:
                    lx, ly, live_lbl = live
                    disp = (node.get("label") or live_lbl or "控件")[:20]
                    return lx, ly, f"#{idx}({disp})", tree
            except Exception:
                pass
    px, py, label = _resolve_point(target, tree)
    return px, py, label, tree


def _register_screenshot(context: Any, jpeg_bytes: bytes) -> tuple[dict | None, str]:
    store = getattr(context, "image_store", None)
    if store is not None:
        try:
            index = store.register(jpeg_bytes, url="browser_screenshot", ext=".jpg")
            attachment = store.attachment(index)
            if attachment:
                return attachment, f"[img:{index}]"
        except Exception as exc:
            logger.warning(f"[Browser] 注册截图失败: {exc}")
    try:
        os.makedirs(_SCREENSHOT_DIR, exist_ok=True)
        path = os.path.join(_SCREENSHOT_DIR, f"browser_{os.getpid()}.jpg")
        with open(path, "wb") as f:
            f.write(jpeg_bytes)
        return None, path
    except OSError as exc:
        logger.warning(f"[Browser] 保存截图失败: {exc}")
        return None, ""


async def collect_browser_state(
    context: Any,
    *,
    screenshot_mode: str = "auto",
    is_entry: bool = False,
) -> tuple[dict[str, Any], dict | None, str, str]:
    """抽取双模浏览器 HUD（Top24 主视觉树 + 原生无障碍树 + 诊断头），并按策略决定是否附带标注截图。"""
    frames = await driver.collect_frames_snapshot(VIEWPORT_PROBE_JS)
    tree = build_browser_tree(frames)

    # 附加原生 CDP 无障碍树、标签页与本轮失败网络请求（任一项在离线/受限环境异常均静默降级）
    try:
        raw_ax = await driver.collect_ax_tree()
        if raw_ax:
            ax_lines, ax_refs = build_ax_snapshot(raw_ax)
            tree["ax_lines"] = ax_lines
            tree["ax_refs"] = ax_refs
    except Exception:
        pass

    try:
        tabs = await driver.list_tabs()
        if isinstance(tabs, list):
            tree["tabs"] = tabs
    except Exception:
        pass

    try:
        failed = driver.consume_failed_requests()
        if failed:
            tree["failed_requests"] = failed
    except Exception:
        pass

    mode = (screenshot_mode or "auto").strip().lower()
    if mode not in ("auto", "blur", "low", "high", "none"):
        mode = "auto"

    is_clear, clarity_reason = assess_visual_clarity(tree, is_entry=is_entry)
    want_shot = False
    high_res = False
    if mode == "high":
        want_shot = True
        high_res = True
    elif mode in ("blur", "low"):
        want_shot = True
        high_res = False
    elif mode == "none":
        want_shot = False
    else:
        want_shot = not is_clear

    attachment = None
    shot_hint = ""
    if want_shot:
        try:
            raw_png = await driver.capture_screenshot()
            annotated = annotate_browser_screenshot(raw_png, tree, high_res=high_res)
            if annotated:
                attachment, shot_hint = _register_screenshot(context, annotated)
        except Exception as exc:
            logger.warning(f"[Browser] 截图标注失败: {exc}")

    return tree, attachment, shot_hint, clarity_reason


async def _run_step(
    spec: dict[str, Any],
    last_tree: dict[str, Any] | None,
    *,
    is_batch_middle: bool = False,
    extracted: dict[str, Any] | None = None,
    shot_mode: str = "auto",
) -> tuple[str, dict[str, Any] | None, str]:
    """执行单条浏览器动作，返回 (步骤描述, 更新后的 last_tree, 附加摘要)。"""
    act = str(spec.get("action") or "inspect").strip().lower()
    target = spec.get("target")
    text = str(spec.get("text") or "")
    url = str(spec.get("url") or "")
    key = str(spec.get("key") or "")
    direction = str(spec.get("direction") or "down")
    selector = str(spec.get("selector") or "")
    clear = bool(spec.get("clear", False))
    seconds = float(spec.get("seconds") or 1.0)
    tab_summary = ""

    if act in ("screenshot", "截图", "看图"):
        act = "inspect"

    if act in ("inspect", "查看", "看看"):
        if not is_batch_middle:
            await driver.wait_until_stable(timeout=2.5)
        return ("inspect" if shot_mode != "high" else "screenshot(high)"), last_tree, ""

    if act in ("open", "goto", "打开", "跳转"):
        dest = (url or str(target or "")).strip()
        if is_batch_middle:
            await driver.navigate(dest, wait_stable=False)
        else:
            await driver.navigate(dest)
        return f"open {dest[:60]}", None, ""

    if act in ("click", "tap", "点击", "double_click", "双击", "hover", "悬停"):
        px, py, label, last_tree = await _resolve_target_point(target, last_tree)
        if act in ("hover", "悬停"):
            if is_batch_middle:
                await driver.hover_at(px, py, wait_stable=False)
            else:
                await driver.hover_at(px, py)
            return f"hover {label}", last_tree, ""
        if act in ("double_click", "双击"):
            if is_batch_middle:
                navigated = bool(await driver.click_at(px, py, click_count=2, wait_stable=False))
            else:
                navigated = bool(await driver.click_at(px, py, click_count=2))
            return f"double_click {label}", (None if navigated else last_tree), ""
        if is_batch_middle:
            navigated = bool(await driver.click_at(px, py, wait_stable=False))
        else:
            navigated = bool(await driver.click_at(px, py))
        return f"click {label}", (None if navigated else last_tree), ""

    if act in ("input", "type", "输入", "fill"):
        if not text:
            raise ValueError("input 需要 text 参数")
        px, py = None, None
        prefix = ""
        if target is not None and str(target).strip():
            px, py, label, last_tree = await _resolve_target_point(target, last_tree)
            prefix = f"{label} + "
        if is_batch_middle:
            await driver.input_text(text, x=px, y=py, clear=clear, wait_stable=False)
        else:
            await driver.input_text(text, x=px, y=py, clear=clear)
        return f'{prefix}input "{text[:20]}"', last_tree, ""

    if act in ("press", "key", "按键"):
        k = (key or str(target or "")).strip()
        if is_batch_middle:
            await driver.press_key(k, wait_stable=False)
        else:
            await driver.press_key(k)
        return f"press {k}", (None if k.lower() in ("enter", "return") else last_tree), ""

    if act in ("scroll", "滚动", "滑动"):
        px, py = None, None
        if target is not None and str(target).strip():
            px, py, _, last_tree = await _resolve_target_point(target, last_tree)
        d = direction.strip().lower()
        if is_batch_middle:
            await driver.scroll(d, x=px, y=py, wait_stable=False)
        else:
            await driver.scroll(d, x=px, y=py)
        return f"scroll {d}", last_tree, ""

    if act in ("back", "后退", "返回"):
        moved = await driver.go_back(wait_stable=False) if is_batch_middle else await driver.go_back()
        return ("back" if moved else "back(已是首页)"), None, ""

    if act in ("forward", "前进"):
        moved = await driver.go_forward(wait_stable=False) if is_batch_middle else await driver.go_forward()
        return ("forward" if moved else "forward(无下一页)"), None, ""

    if act in ("reload", "refresh", "刷新"):
        if is_batch_middle:
            await driver.reload(wait_stable=False)
        else:
            await driver.reload()
        return "reload", None, ""

    if act in ("wait", "等待"):
        sec = max(0.1, min(seconds, 8.0))
        await asyncio.sleep(sec)
        if not is_batch_middle:
            await driver.wait_until_stable(timeout=3.0)
        return f"wait {sec:.1f}s", last_tree, ""

    if act in ("wait_for", "等待元素", "wait_selector"):
        sel = selector or (_parse_css_selector(target) or "")
        txt = text or ("" if sel else str(target or ""))
        timeout = max(0.5, min(float(spec.get("timeout") or spec.get("seconds") or 5.0), 15.0))
        matched = await driver.wait_for(selector=sel, text=txt, timeout=timeout)
        return f"wait_for {matched[:30]}", None, ""

    if act in ("extract", "提取", "抓取"):
        sel = selector or (_parse_css_selector(target) or str(target or "")).strip()
        attr = str(spec.get("attr") or spec.get("extract_attr") or "text")
        limit = int(spec.get("limit") or 20)
        key_name = str(spec.get("as") or spec.get("name") or sel[:24] or "items")
        values = await driver.extract_structured(sel, attr=attr, limit=limit)
        if extracted is not None:
            extracted[key_name] = values
        return f"extract {sel[:24]} ({len(values)}条)", last_tree, ""

    if act in ("tabs", "list_tabs", "标签页"):
        tabs = await driver.list_tabs()
        lines = [
            f"[#{t['index']}] {'*当前* ' if t['active'] else ''}{t['title'] or '无标题'} | {t['url']}"
            for t in tabs[:15]
        ]
        tab_summary = "当前打开的标签页：\n" + ("\n".join(lines) if lines else "（暂无标签页）")
        return "tabs", last_tree, tab_summary

    if act in ("switch_tab", "切标签"):
        if target is None or not str(target).strip():
            raise ValueError("switch_tab 需要 target 指定标签页编号（如 2）或标题/URL关键词")
        switched = await driver.switch_tab(target)
        if not is_batch_middle:
            await driver.wait_until_stable(timeout=3.0)
        return f"switch_tab #{switched.get('index')} {switched.get('title', '')[:20]}", None, ""

    if act in ("new_tab", "新标签"):
        dest = (url or str(target or "") or "about:blank").strip()
        if is_batch_middle:
            await driver.new_tab(dest, wait_stable=False)
        else:
            await driver.new_tab(dest)
        return f"new_tab {dest[:40]}", None, ""

    if act in ("close_tab", "关标签"):
        closed = await driver.close_tab(target)
        await driver.ensure_connected()
        return f"close_tab {str(closed)[:24]}", None, ""

    raise ValueError(f"不支持的浏览器 action: {act}")


def _format_extracted_block(extracted: dict[str, Any]) -> str:
    if not extracted:
        return ""
    try:
        rendered = json.dumps(extracted, ensure_ascii=False, indent=2)
    except Exception:
        rendered = str(extracted)
    if len(rendered) > 2200:
        rendered = rendered[:2200] + "\n...（已截断）"
    return f"[提取结果]\n{rendered}"


async def browser_action_tool(
    context: Any,
    action: str = "inspect",
    target: str | None = None,
    text: str = "",
    url: str = "",
    key: str = "",
    direction: str = "down",
    screenshot: str = "auto",
    clear: bool = False,
    seconds: float = 1.0,
    note: str = "",
    remember: bool = True,
    steps: list[dict[str, Any]] | None = None,
    step_delay: float = _DEFAULT_STEP_DELAY,
    selector: str = "",
    extract_attr: str = "text",
    observation: str = "",
    intention: str = "",
) -> ToolResult:
    """在浏览器聚焦模式下查看或操控宿主机 Chrome 页面（支持单步原子动作与 steps 声明式操作链批量执行）。"""
    t0 = time.monotonic()
    act = (action or "inspect").strip().lower()
    cid = str(getattr(context, "chat_id", "") or "default")
    shot_mode = (screenshot or "auto").strip().lower()
    if act in ("screenshot", "截图", "看图"):
        act = "inspect"
        if shot_mode in ("auto", "none", ""):
            shot_mode = "high"

    is_batch = bool(steps and isinstance(steps, list)) or act in ("batch", "chain", "批量")
    if is_batch:
        act = "batch"

    executed_steps: list[str] = []
    extracted: dict[str, Any] = {}
    tab_summary = ""
    batch_error: str | None = None
    tree: dict[str, Any] | None = None
    attachment = None
    shot_hint = ""
    clarity_reason = ""

    try:
        async with BROWSER_LOCK:
            await driver.ensure_connected()
            last_tree = _LAST_BROWSER_TREES.get(cid)

            if is_batch:
                if not steps or not isinstance(steps, list):
                    raise ValueError("batch 模式需要传入非空的 steps 操作链列表")
                if len(steps) > _MAX_BATCH_STEPS:
                    raise ValueError(f"单次操作链最多支持 {_MAX_BATCH_STEPS} 步，当前传了 {len(steps)} 步")

                total_n = len(steps)
                base_delay = max(0.0, min(float(step_delay if step_delay is not None else _DEFAULT_STEP_DELAY), 3.0))
                for idx, step_item in enumerate(steps):
                    if not isinstance(step_item, dict):
                        raise ValueError(f"steps[{idx}] 必须是对象字典")
                    is_mid = idx < total_n - 1
                    try:
                        desc, last_tree, extra_tab = await _run_step(
                            step_item,
                            last_tree,
                            is_batch_middle=is_mid,
                            extracted=extracted,
                            shot_mode=shot_mode,
                        )
                        executed_steps.append(desc)
                        if extra_tab:
                            tab_summary = extra_tab
                        if is_mid:
                            step_act = str(step_item.get("action") or "").strip().lower()
                            raw_d = step_item.get("delay")
                            d = max(0.0, min(float(raw_d), 3.0)) if raw_d is not None else (0.0 if step_act in _NO_DELAY_AFTER_ACTS else base_delay)
                            if d > 0:
                                await asyncio.sleep(d)
                    except (ValueError, BrowserActionError, TimeoutError) as exc:
                        batch_error = f"第 {idx + 1}/{total_n} 步 ({step_item.get('action', '?')}) 失败: {exc}"
                        break
                # 链尾（无论全部成功或中途失败）统一采集一次最新页面快照，便于一次到位或现场自愈
                tree, attachment, shot_hint, clarity_reason = await collect_browser_state(
                    context,
                    screenshot_mode=shot_mode,
                )
                _LAST_BROWSER_TREES[cid] = tree
            else:
                single_spec: dict[str, Any] = {
                    "action": act,
                    "target": target,
                    "text": text,
                    "url": url,
                    "key": key,
                    "direction": direction,
                    "selector": selector,
                    "attr": extract_attr,
                    "clear": clear,
                    "seconds": seconds,
                }
                desc, _, extra_tab = await _run_step(
                    single_spec,
                    last_tree,
                    is_batch_middle=False,
                    extracted=extracted,
                    shot_mode=shot_mode,
                )
                executed_steps.append(desc)
                if extra_tab:
                    tab_summary = extra_tab

                tree, attachment, shot_hint, clarity_reason = await collect_browser_state(
                    context,
                    screenshot_mode=shot_mode,
                )
                _LAST_BROWSER_TREES[cid] = tree

    except BrowserUnavailableError as exc:
        return ToolResult(
            success=False,
            content=str(exc),
            error="browser_unavailable",
            data={"action": act, "note": note or ""},
            name="browser_action",
        )
    except (ValueError, BrowserActionError) as exc:
        return ToolResult(
            success=False,
            content=str(exc),
            error="invalid_action",
            data={"action": act, "note": note or ""},
            name="browser_action",
        )
    except TimeoutError as exc:
        return ToolResult(
            success=False,
            content=f"浏览器操作超时: {exc}",
            error="timeout",
            data={"action": act, "note": note or ""},
            name="browser_action",
        )
    except Exception as exc:
        logger.error(f"[Browser] {act} 失败: {exc}")
        return ToolResult(
            success=False,
            content=f"浏览器操作失败: {exc}",
            error="action_failed",
            data={"action": act, "note": note or ""},
            name="browser_action",
        )

    step_note = note or intention or observation
    if act != "inspect" or focus_manager.is_focused(cid, "browser"):
        focus_manager.record_step(cid, " / ".join(executed_steps), step_note, domain="browser")

    lines: list[str] = []
    if batch_error:
        done_str = " -> ".join(executed_steps) if executed_steps else "（无）"
        lines.append(f"操作链中途中断 | 已完成: {done_str} | 原因: {batch_error}")
    else:
        lines.append(f"已完成: {' -> '.join(executed_steps)}")
    if tab_summary:
        lines.append(tab_summary)
    if extracted:
        lines.append(_format_extracted_block(extracted))
    if tree is not None:
        lines.append(format_browser_tree(tree))
    if shot_hint:
        kind_label = "高清截图" if shot_mode == "high" else "720p 标注截图"
        lines.append(f"已附{kind_label} {shot_hint}（大号红框/橙框编号与上面 [#编号] 一一对应）")
    else:
        lines.append(
            f"（控件与文本明确 [{clarity_reason}]，已省去截图；如需确认视觉细节可传 screenshot=\"high\" 或 action=\"screenshot\"）"
        )

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return ToolResult(
        success=(batch_error is None),
        content="\n".join(lines),
        error=("batch_step_failed" if batch_error else None),
        data={
            "action": act,
            "steps": executed_steps,
            "extracted": extracted or None,
            "url": (tree or {}).get("url") or "",
            "title": (tree or {}).get("title") or "",
            "node_count": len((tree or {}).get("nodes") or []),
            "ax_ref_count": len((tree or {}).get("ax_refs") or {}),
            "clarity": clarity_reason,
            "screenshot": attachment,
            "note": step_note or "",
            "observation": observation or "",
            "intention": intention or "",
            "elapsed_ms": elapsed_ms,
            "no_persist": not remember,
        },
        name="browser_action",
    )

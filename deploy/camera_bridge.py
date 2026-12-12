#!/usr/bin/env python3
"""宿主机轻量摄像头 + 电脑桌面抓屏桥接服务（仅监听 127.0.0.1）。

设计原因（与 ADB server / Chrome CDP 同范式）：
- 容器以 `--network host` 访问 `http://127.0.0.1:8779/capture`，无需把 `/dev/video*`
  或 X11 socket 透传进 Docker；
- 外置 USB 摄像头热插拔、USB 休眠重置后 `/dev/video*` 节点变化完全无需重启容器；
- 通过 `/dev/v4l/by-id` 精确锁定外置摄像头，绝不误访问笔记本内置镜头。
"""
from __future__ import annotations

import base64
import concurrent.futures
import glob
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

HOST = os.environ.get("YUKI_CAMERA_HOST", "127.0.0.1")
PORT = int(os.environ.get("YUKI_CAMERA_PORT", "8779"))

DEFAULT_CAMERA_DEVICE = os.environ.get(
    "YUKI_CAMERA_DEVICE",
    "/dev/v4l/by-id/usb-HRY_USB_Camera_20191109-video-index0",
)
CAMERA_ID_HINT = os.environ.get("YUKI_CAMERA_ID_HINT", "HRY_USB_Camera")
CAMERA_EXCLUDE_HINTS = ("Azurewave", "Integrated", "HD_Camera")

CAMERA_SIZE = os.environ.get("YUKI_CAMERA_SIZE", "1280x720")
CAMERA_WARMUP_FRAMES = max(0, int(os.environ.get("YUKI_CAMERA_WARMUP_FRAMES", "8")))
CAMERA_ROTATE = int(os.environ.get("YUKI_CAMERA_ROTATE", "0")) % 360
CAMERA_JPEG_Q = os.environ.get("YUKI_CAMERA_JPEG_QUALITY", "4")
CAMERA_TIMEOUT = float(os.environ.get("YUKI_CAMERA_CMD_TIMEOUT", "10"))

SCREEN_DISPLAY = os.environ.get("YUKI_SCREEN_DISPLAY", ":0")
SCREEN_XAUTHORITY = os.environ.get("YUKI_SCREEN_XAUTHORITY", "/home/asumi/.Xauthority")
SCREEN_MAX_WIDTH = max(320, int(os.environ.get("YUKI_SCREEN_MAX_WIDTH", "1280")))
SCREEN_JPEG_Q = os.environ.get("YUKI_SCREEN_JPEG_QUALITY", "4")
SCREEN_TIMEOUT = float(os.environ.get("YUKI_SCREEN_CMD_TIMEOUT", "6"))

_CAMERA_LOCK = threading.Lock()
_SCREEN_LOCK = threading.Lock()
_CHROME_LOCK = threading.Lock()

CHROME_UNIT = os.environ.get("YUKI_CHROME_UNIT", "yuki-chrome.service")
CHROME_CDP_PORT = int(os.environ.get("YUKI_CHROME_CDP_PORT", "9222"))
_chrome_owned_by_yuki = False
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_cdp_ready(port: int = CHROME_CDP_PORT, timeout: float = 1.5) -> bool:
    """无代理探测本机 Chrome CDP 调试端口是否就绪。"""
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        with _NO_PROXY_OPENER.open(url, timeout=timeout) as resp:
            return getattr(resp, "status", 200) == 200
    except Exception:
        return False


def _is_chrome_service_active(unit: str = CHROME_UNIT) -> bool:
    try:
        res = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", unit],
            timeout=3,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def chrome_status() -> dict[str, Any]:
    with _CHROME_LOCK:
        owned = _chrome_owned_by_yuki
    return {
        "ok": True,
        "unit": CHROME_UNIT,
        "cdp_port": CHROME_CDP_PORT,
        "cdp_ready": _is_cdp_ready(),
        "service_active": _is_chrome_service_active(),
        "owned_by_yuki": owned,
    }


def chrome_start(wait_timeout: float = 12.0) -> dict[str, Any]:
    """按需拉起 yuki-chrome.service；若 CDP 已在线则直接复用且不接管生命周期。"""
    global _chrome_owned_by_yuki
    with _CHROME_LOCK:
        if _is_cdp_ready():
            return {
                "ok": True,
                "already_running": True,
                "launched": False,
                "owned_by_yuki": _chrome_owned_by_yuki,
            }

        try:
            subprocess.run(
                ["systemctl", "--user", "reset-failed", CHROME_UNIT],
                timeout=3,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            res = subprocess.run(
                ["systemctl", "--user", "start", CHROME_UNIT],
                timeout=10,
                check=False,
                capture_output=True,
                text=True,
            )
        except Exception as exc:
            return {"ok": False, "error": f"systemctl_start_error: {exc}"}

        if res.returncode != 0:
            err = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
            return {"ok": False, "error": f"systemctl_start_failed: {err}"}

        deadline = time.monotonic() + max(2.0, wait_timeout)
        while time.monotonic() < deadline:
            if _is_cdp_ready(timeout=1.0):
                _chrome_owned_by_yuki = True
                return {
                    "ok": True,
                    "already_running": False,
                    "launched": True,
                    "owned_by_yuki": True,
                }
            time.sleep(0.3)

        # 启动超时则回收，避免残留空窗口
        subprocess.run(
            ["systemctl", "--user", "stop", CHROME_UNIT],
            timeout=8,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _chrome_owned_by_yuki = False
        return {"ok": False, "error": "chrome_cdp_start_timeout"}


def chrome_stop(*, force: bool = False) -> dict[str, Any]:
    """关闭由 Yuki 按需拉起的 yuki-chrome.service；绝不误杀机主自己打开的 Chrome。"""
    global _chrome_owned_by_yuki
    with _CHROME_LOCK:
        if not force and not _chrome_owned_by_yuki:
            return {
                "ok": True,
                "stopped": False,
                "reason": "not_owned",
                "owned_by_yuki": False,
            }
        try:
            res = subprocess.run(
                ["systemctl", "--user", "stop", CHROME_UNIT],
                timeout=10,
                check=False,
                capture_output=True,
                text=True,
            )
        except Exception as exc:
            return {"ok": False, "error": f"systemctl_stop_error: {exc}"}

        _chrome_owned_by_yuki = False
        if res.returncode != 0:
            err = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
            return {"ok": False, "error": f"systemctl_stop_failed: {err}"}
        return {"ok": True, "stopped": True, "owned_by_yuki": False}


def resolve_camera_device(
    preferred: str = DEFAULT_CAMERA_DEVICE,
    id_hint: str = CAMERA_ID_HINT,
    by_id_dir: str = "/dev/v4l/by-id",
) -> str | None:
    """解析外置摄像头设备路径；绝不回退到内置摄像头。"""
    if preferred and os.path.exists(preferred):
        return preferred

    pattern = os.path.join(by_id_dir, "*-video-index0")
    candidates = sorted(glob.glob(pattern))
    if id_hint:
        for path in candidates:
            if id_hint.lower() in os.path.basename(path).lower():
                return path

    # 若指定名称变化，仅在明确排除内置镜头的前提下回退到其它外置 index0
    for path in candidates:
        name = os.path.basename(path)
        if not any(ex.lower() in name.lower() for ex in CAMERA_EXCLUDE_HINTS):
            return path
    return None


def _rotate_filter(rotate: int) -> str:
    deg = int(rotate) % 360
    if deg == 90:
        return "transpose=1"
    if deg == 180:
        return "hflip,vflip"
    if deg == 270:
        return "transpose=2"
    return ""


def build_camera_ffmpeg_cmd(
    device: str,
    *,
    video_size: str = CAMERA_SIZE,
    warmup_frames: int = CAMERA_WARMUP_FRAMES,
    rotate: int = CAMERA_ROTATE,
    jpeg_q: str = CAMERA_JPEG_Q,
) -> list[str]:
    """构造单帧抓取外置摄像头的 ffmpeg 命令（零磁盘临时文件）。"""
    filters: list[str] = []
    if warmup_frames > 0:
        filters.append(f"select=gte(n\\,{warmup_frames})")
    rot = _rotate_filter(rotate)
    if rot:
        filters.append(rot)

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
        "-input_format",
        "mjpeg",
        "-video_size",
        video_size,
        "-i",
        device,
    ]
    if filters:
        cmd.extend(["-vf", ",".join(filters)])
    cmd.extend([
        "-frames:v",
        "1",
        "-q:v",
        str(jpeg_q),
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ])
    return cmd


def _screen_env() -> dict[str, str]:
    env = dict(os.environ)
    env["DISPLAY"] = SCREEN_DISPLAY
    if SCREEN_XAUTHORITY:
        env["XAUTHORITY"] = SCREEN_XAUTHORITY
    return env


def detect_screen_size(env: dict[str, str] | None = None) -> str:
    """通过 xrandr 动态探测当前 X11 桌面分辨率，失败时回退 1920x1080。"""
    try:
        out = subprocess.check_output(
            ["xrandr", "--current"],
            env=env or _screen_env(),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
        m = re.search(r"current\s+(\d+)\s*x\s*(\d+)", out)
        if m:
            return f"{m.group(1)}x{m.group(2)}"
    except Exception:
        pass
    return "1920x1080"


def capture_camera_jpeg() -> tuple[bytes | None, str]:
    """抓取一帧外置摄像头 JPEG 字节。"""
    device = resolve_camera_device()
    if not device:
        return None, "external_camera_not_found"

    cmd = build_camera_ffmpeg_cmd(device)
    with _CAMERA_LOCK:
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=CAMERA_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None, "camera_capture_timeout"
        except OSError as exc:
            return None, f"camera_exec_error:{exc}"

    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()[:200]
        return None, f"camera_ffmpeg_failed:{err or proc.returncode}"
    return proc.stdout, ""


def capture_screen_jpeg() -> tuple[bytes | None, str]:
    """抓取当前宿主机 X11 桌面截图 JPEG 字节（零磁盘临时文件）。"""
    env = _screen_env()
    size = detect_screen_size(env)
    display_input = SCREEN_DISPLAY if "." in SCREEN_DISPLAY else f"{SCREEN_DISPLAY}.0"
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "x11grab",
        "-video_size",
        size,
        "-i",
        display_input,
        "-frames:v",
        "1",
        "-vf",
        f"scale='min({SCREEN_MAX_WIDTH},iw)':-1",
        "-q:v",
        str(SCREEN_JPEG_Q),
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    with _SCREEN_LOCK:
        try:
            proc = subprocess.run(
                cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=SCREEN_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None, "screen_capture_timeout"
        except OSError as exc:
            return None, f"screen_exec_error:{exc}"

    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()[:200]
        return None, f"screen_ffmpeg_failed:{err or proc.returncode}"
    return proc.stdout, ""


def capture_both() -> dict[str, Any]:
    """并行抓取外置摄像头画面与当前电脑桌面截图。"""
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        cam_fut = pool.submit(capture_camera_jpeg)
        scr_fut = pool.submit(capture_screen_jpeg)
        cam_bytes, cam_err = cam_fut.result()
        scr_bytes, scr_err = scr_fut.result()

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    ok = bool(cam_bytes or scr_bytes)
    return {
        "ok": ok,
        "camera_b64": base64.b64encode(cam_bytes).decode("ascii") if cam_bytes else "",
        "screen_b64": base64.b64encode(scr_bytes).decode("ascii") if scr_bytes else "",
        "camera_error": cam_err,
        "screen_error": scr_err,
        "elapsed_ms": elapsed_ms,
    }


class CameraBridgeHandler(BaseHTTPRequestHandler):
    """极简本地 HTTP 处理器。"""

    def log_message(self, format: str, *args: Any) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{ts}] [camera_bridge] {format % args}", flush=True)

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_jpeg(self, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/health":
            dev = resolve_camera_device()
            self._send_json(
                200,
                {
                    "ok": True,
                    "camera_present": bool(dev),
                    "device": dev or "",
                    "rotate": CAMERA_ROTATE,
                    "display": SCREEN_DISPLAY,
                },
            )
            return

        if path == "/capture":
            payload = capture_both()
            self._send_json(200 if payload["ok"] else 503, payload)
            return

        if path == "/capture/camera":
            data, err = capture_camera_jpeg()
            if data:
                self._send_jpeg(data)
            else:
                self._send_json(503, {"ok": False, "error": err})
            return

        if path == "/capture/screen":
            data, err = capture_screen_jpeg()
            if data:
                self._send_jpeg(data)
            else:
                self._send_json(503, {"ok": False, "error": err})
            return

        if path == "/chrome/status":
            self._send_json(200, chrome_status())
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        # 丢弃可选请求体，避免 keep-alive 粘包
        length = int(self.headers.get("Content-Length") or 0)
        if length > 0:
            try:
                self.rfile.read(min(length, 65536))
            except Exception:
                pass

        if path == "/chrome/start":
            payload = chrome_start()
            self._send_json(200 if payload.get("ok") else 503, payload)
            return

        if path == "/chrome/stop":
            force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
            payload = chrome_stop(force=force)
            self._send_json(200 if payload.get("ok") else 500, payload)
            return

        self._send_json(404, {"ok": False, "error": "not_found"})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), CameraBridgeHandler)
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    print(
        f"[{ts}] [camera_bridge] listening on http://{HOST}:{PORT} "
        f"(device={resolve_camera_device() or 'not_connected'}, rotate={CAMERA_ROTATE}, display={SCREEN_DISPLAY})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

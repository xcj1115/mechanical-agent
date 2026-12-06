"""Mechanical Agent Desktop & CAD MCP Server (stdio).

Runs under Antigravity's interactive desktop session (WinSta0\\Default) so
Antigravity can inspect desktop windows, capture screenshots, check live
SolidWorks/AutoCAD COM status, and run Mechanical Agent jobs/smoke tests with
live CAD automation.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

from mcp.server.fastmcp import FastMCP
from PIL import ImageGrab
import pythoncom
import win32con
import win32gui
import win32process

from cad_sources import CAD_REVISION, running_app

ROOT = Path(__file__).resolve().parent
MECH_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
DESKTOP_ENGINE = ROOT / "desktop_engine.py"
SMOKE_TEST = ROOT / "desktop" / "tests" / "smoke.cjs"

mcp = FastMCP("mechanical-agent")


def _desktop_context() -> dict[str, str]:
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32

    def _obj_name(handle: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        needed = ctypes.c_uint(0)
        ok = u32.GetUserObjectInformationW(handle, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed))
        return buf.value if ok else f"error:{ctypes.GetLastError()}"

    return {
        "window_station": _obj_name(u32.GetProcessWindowStation()),
        "desktop": _obj_name(u32.GetThreadDesktop(k32.GetCurrentThreadId())),
    }


def _enum_visible_windows() -> list[dict[str, Any]]:
    windows: list[dict[str, Any]] = []

    def _callback(hwnd: int, _extra: Any) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return True
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            minimized = bool(win32gui.IsIconic(hwnd))
        except Exception:
            return True
        windows.append({
            "hwnd": hwnd,
            "pid": pid,
            "title": title,
            "rect": [left, top, right, bottom],
            "minimized": minimized,
        })
        return True

    win32gui.EnumWindows(_callback, None)
    return windows


def _probe_com(name: str) -> dict[str, Any]:
    pythoncom.CoInitialize()
    try:
        app = running_app(name)
        return {"connected": True, "version": str(app.invoke(CAD_REVISION[name]))}
    except Exception as exc:
        return {"connected": False, "error": str(exc)}
    finally:
        pythoncom.CoUninitialize()


@mcp.tool()
def cad_desktop_status(include_windows: bool = True, max_windows: int = 40) -> dict[str, Any]:
    """Check current WindowStation/Desktop name, live SolidWorks & AutoCAD COM status, and visible desktop windows."""
    ctx = _desktop_context()
    windows = _enum_visible_windows() if include_windows else []
    return {
        "desktop_context": ctx,
        "solidworks": _probe_com("SolidWorks"),
        "autocad": _probe_com("AutoCAD"),
        "visible_window_count": len(windows),
        "windows": windows[: max(0, min(max_windows, 100))],
    }


@mcp.tool()
def desktop_screenshot(
    output_path: str,
    window_title_contains: str | None = None,
    pid: int | None = None,
) -> dict[str, Any]:
    """Capture the interactive desktop or a specific matching window to a PNG file."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    bbox = None
    matched = None
    if window_title_contains or pid is not None:
        needle = (window_title_contains or "").lower()
        for win in _enum_visible_windows():
            if pid is not None and win["pid"] != pid:
                continue
            if needle and needle not in win["title"].lower():
                continue
            left, top, right, bottom = win["rect"]
            if right > left and bottom > top and not win["minimized"]:
                bbox = (left, top, right, bottom)
                matched = win
                break
        if matched is None:
            return {"ok": False, "error": "未找到匹配的可见非最小化窗口。"}
    image = ImageGrab.grab(bbox=bbox, all_screens=(bbox is None))
    image.save(target)
    return {
        "ok": True,
        "path": str(target),
        "size": list(image.size),
        "matched_window": matched,
        "desktop_context": _desktop_context(),
    }


@mcp.tool()
def desktop_window_action(
    action: str,
    window_title_contains: str | None = None,
    pid: int | None = None,
    hwnd: int | None = None,
) -> dict[str, Any]:
    """Perform a standard window action ('focus', 'restore', 'minimize', 'close') on a matching desktop window."""
    if action not in {"focus", "restore", "minimize", "close"}:
        return {"ok": False, "error": f"不支持的动作: {action}"}
    if hwnd is None and pid is None and not window_title_contains:
        return {"ok": False, "error": "必须提供 hwnd、pid 或 window_title_contains 之一。"}

    needle = (window_title_contains or "").lower()
    target = None
    for win in _enum_visible_windows():
        if hwnd is not None and win["hwnd"] != hwnd:
            continue
        if pid is not None and win["pid"] != pid:
            continue
        if needle and needle not in win["title"].lower():
            continue
        target = win
        break

    if target is None:
        return {"ok": False, "error": "未找到匹配的可见窗口。"}

    wh = target["hwnd"]
    try:
        if action == "restore":
            win32gui.ShowWindow(wh, win32con.SW_RESTORE)
        elif action == "minimize":
            win32gui.ShowWindow(wh, win32con.SW_MINIMIZE)
        elif action == "focus":
            if win32gui.IsIconic(wh):
                win32gui.ShowWindow(wh, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(wh)
        elif action == "close":
            win32gui.PostMessage(wh, win32con.WM_CLOSE, 0, 0)
        return {"ok": True, "action": action, "window": target}
    except Exception as exc:
        return {"ok": False, "action": action, "window": target, "error": str(exc)}


@mcp.tool()
def mechanical_agent_run_job(
    module: str,
    sources: list[str],
    output_dir: str,
    mode: str = "models",
    pdf_page: int | None = None,
    model_name: str | None = None,
    effort: str = "low",
    notes: str = "",
    use_isolated_profile: bool = True,
    timeout_seconds: int = 420,
) -> dict[str, Any]:
    """Run Mechanical Agent desktop_engine.py --desktop-request on the interactive desktop with live SolidWorks/AutoCAD COM.

    Args:
        module: 'cad_to_sw' or 'sw_to_cad'.
        sources: List of absolute source file paths.
        output_dir: Directory where task outputs are saved.
        mode: 'models' (staged model collaboration + native CAD) or 'local' (local CAD only).
        pdf_page: 1-based page number when source is a multi-page PDF.
        model_name: Optional model name from user settings (e.g. 'glm-5.3-flash') to force across stages in isolated profile.
        effort: Reasoning effort ('low', 'medium', 'high', 'default').
        notes: Optional user task notes.
        use_isolated_profile: When True and model_name is set, copies matching profiles to a temp MECH_AGENT_PROFILE_DIR without modifying real settings.
        timeout_seconds: Subprocess timeout in seconds (max 900).
    """
    if module not in {"cad_to_sw", "sw_to_cad"}:
        return {"ok": False, "error": f"不支持的 module: {module}"}
    if mode not in {"models", "local"}:
        return {"ok": False, "error": f"不支持的 mode: {mode}"}
    if not sources:
        return {"ok": False, "error": "sources 不能为空。"}
    if not MECH_PYTHON.exists() or not DESKTOP_ENGINE.exists():
        return {"ok": False, "error": f"未找到 Mechanical Agent 引擎: {DESKTOP_ENGINE}"}

    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    timeout = max(30, min(int(timeout_seconds), 900))

    with tempfile.TemporaryDirectory(prefix="mech-mcp-") as tmp:
        tmp_path = Path(tmp)
        env = {**os.environ, "PYTHONUTF8": "1"}
        inference: dict[str, Any] = {}

        if mode == "models" and model_name:
            settings_file = Path(os.environ.get("LOCALAPPDATA", "")) / "CadWorkbench" / "settings.json"
            if not settings_file.exists():
                return {"ok": False, "error": f"未找到用户模型配置文件: {settings_file}"}
            raw_cfg = json.loads(settings_file.read_text(encoding="utf-8"))
            profiles = raw_cfg.get("profiles", [])
            matched = [p for p in profiles if str(p.get("model", "")).lower() == model_name.lower()]
            if not matched:
                return {"ok": False, "error": f"未在用户配置中找到模型: {model_name}"}
            inference = {"modelId": matched[0]["id"], "effort": effort}
            if use_isolated_profile:
                iso_dir = tmp_path / "profile"
                iso_dir.mkdir(parents=True, exist_ok=True)
                iso_cfg = {**raw_cfg, "routes": {}}
                (iso_dir / "settings.json").write_text(
                    json.dumps(iso_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                env["MECH_AGENT_PROFILE_DIR"] = str(iso_dir)

        request: dict[str, Any] = {
            "action": "run",
            "module": module,
            "mode": mode,
            "sources": sources,
            "output": str(out_path),
            "cancelFile": str(tmp_path / "cancel"),
            "notes": notes,
        }
        if pdf_page is not None:
            request["pdfPage"] = int(pdf_page)
        if inference:
            request["inference"] = inference

        started = time.monotonic()
        proc = subprocess.Popen(
            [str(MECH_PYTHON), str(DESKTOP_ENGINE), "--desktop-request"],
            cwd=str(ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            stdout_b, stderr_b = proc.communicate(json.dumps(request).encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            return {"ok": False, "error": f"执行超时（>{timeout}s）。", "desktop_context": _desktop_context()}

        events: list[dict[str, Any]] = []
        final_result: dict[str, Any] | None = None
        for raw_line in stdout_b.decode("utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "progress":
                events.append({"label": msg.get("label"), "detail": msg.get("detail")})
            elif msg.get("type") == "error":
                events.append({"label": "error", "detail": msg.get("message") or msg.get("detail")})
            elif msg.get("type") == "result":
                final_result = msg.get("value")

        return {
            "ok": proc.returncode == 0 and bool(final_result and final_result.get("status") == "complete"),
            "returncode": proc.returncode,
            "duration_seconds": round(time.monotonic() - started, 2),
            "desktop_context": _desktop_context(),
            "events": events[-40:],
            "result": final_result,
            "stderr": stderr_b.decode("utf-8", errors="replace")[-1200:] if stderr_b else "",
        }


@mcp.tool()
def mechanical_agent_build_plan(source: str, plan_path: str, output_dir: str, timeout_seconds: int = 300) -> dict[str, Any]:
    """Build and reopen-verify a native SolidWorks part from an existing reviewed 建模执行记录.json (no model calls).

    Args:
        source: Absolute path of the source PDF/photo the plan was reviewed against (SHA-256 must match).
        plan_path: Absolute path of the 建模执行记录.json produced by the staged model workflow.
        output_dir: Directory where the native CAD job folder is created.
        timeout_seconds: Subprocess timeout in seconds (max 900).
    """
    script = ROOT / "native_from_plan.py"
    if not MECH_PYTHON.exists() or not script.exists():
        return {"ok": False, "error": f"未找到本地建模脚本: {script}"}
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    timeout = max(30, min(int(timeout_seconds), 900))
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [str(MECH_PYTHON), str(script), source, plan_path, output_dir],
            cwd=str(ROOT), stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"本地建模超时（>{timeout}s）。", "desktop_context": _desktop_context()}
    payload: dict[str, Any] = {}
    for line in reversed(proc.stdout.splitlines()):
        if line.strip().startswith("{"):
            try:
                payload = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    return {**payload, "returncode": proc.returncode, "duration_seconds": round(time.monotonic() - started, 2),
            "desktop_context": _desktop_context(), "stderr": proc.stderr[-1500:]}


@mcp.tool()
def mechanical_agent_run_smoke(timeout_seconds: int = 300) -> dict[str, Any]:
    """Run Mechanical Agent's desktop/tests/smoke.cjs end-to-end Electron + SolidWorks/AutoCAD test on WinSta0\\Default."""
    if not SMOKE_TEST.exists():
        return {"ok": False, "error": f"未找到 smoke.cjs: {SMOKE_TEST}"}
    timeout = max(30, min(int(timeout_seconds), 600))
    started = time.monotonic()
    try:
        proc = subprocess.run(
            ["node", str(SMOKE_TEST)],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"smoke.cjs 执行超时（>{timeout}s）。", "desktop_context": _desktop_context()}

    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "duration_seconds": round(time.monotonic() - started, 2),
        "desktop_context": _desktop_context(),
        "stdout": proc.stdout[-4000:],
        "stderr": proc.stderr[-2000:],
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")

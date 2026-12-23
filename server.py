#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
豆包「手机操控」桥接服务
=================================
一份代码同时干三件事：
1) 对豆包提供 MCP 工具（streamable HTTP，路径 /mcp）
2) 给手机端小程序提供两个接口：/bridge/poll 取指令、/bridge/report 交结果
3) 提供 /health 方便探活

手机全程只做"往外发请求"，所以不需要公网入站、不需要内网穿透。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
import uuid
from typing import Any, Dict, Optional

from mcp.server.mcpserver import MCPServer
from mcp.types import ImageContent, TextContent
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------
BRIDGE_TOKEN = os.environ.get("BRIDGE_TOKEN", "").strip()
if not BRIDGE_TOKEN:
    # 没配就自动生成一个并落盘，方便你把同一串抄到手机端
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".bridge_token")
    if os.path.exists(_p):
        BRIDGE_TOKEN = open(_p, encoding="utf-8").read().strip()
    else:
        BRIDGE_TOKEN = uuid.uuid4().hex[:24]
        with open(_p, "w", encoding="utf-8") as f:
            f.write(BRIDGE_TOKEN)

ONLINE_WINDOW = float(os.environ.get("BRIDGE_ONLINE_WINDOW", "20"))  # 秒
DEFAULT_TIMEOUT = float(os.environ.get("BRIDGE_TIMEOUT", "25"))


def _envint(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except Exception:
        return default


# --------------------------------------------------------------------------
# 指令中枢
# --------------------------------------------------------------------------
class Hub:
    def __init__(self) -> None:
        self.queue: "asyncio.Queue[str]" = asyncio.Queue()
        self.pending: Dict[str, Dict[str, Any]] = {}
        self.waiters: Dict[str, asyncio.Future] = {}
        self.last_seen: float = 0.0
        self.device: Dict[str, Any] = {}
        self.lock = asyncio.Lock()

    # ---- 豆包侧：下发一条指令并等结果 ----
    async def submit(self, action: str, args: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        if not self.online:
            return {
                "ok": False,
                "error": "手机端没有在线。请先在手机上启动 termux 里的 phone_agent.py，"
                         "确认它打印出『已连上云端』。",
            }
        async with self.lock:
            cid = uuid.uuid4().hex[:12]
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            self.pending[cid] = {"id": cid, "action": action, "args": args, "ts": time.time()}
            self.waiters[cid] = fut
            await self.queue.put(cid)
            try:
                return await asyncio.wait_for(fut, timeout=timeout)
            except asyncio.TimeoutError:
                self.pending.pop(cid, None)
                self.waiters.pop(cid, None)
                return {"ok": False, "error": f"等了 {int(timeout)} 秒手机没回结果，可能锁屏了或 adb 断了。"}
            finally:
                self.waiters.pop(cid, None)
                self.pending.pop(cid, None)

    @property
    def online(self) -> bool:
        return (time.time() - self.last_seen) < ONLINE_WINDOW

    # ---- 手机侧：取一条指令 ----
    def take(self) -> Optional[Dict[str, Any]]:
        self.last_seen = time.time()
        try:
            cid = self.queue.get_nowait()
        except asyncio.QueueEmpty:
            return None
        return self.pending.get(cid)

    # ---- 手机侧：交结果 ----
    def finish(self, payload: Dict[str, Any]) -> bool:
        self.last_seen = time.time()
        cid = str(payload.get("id", ""))
        if payload.get("device"):
            self.device = payload["device"]
        fut = self.waiters.get(cid)
        if fut and not fut.done():
            fut.set_result(payload)
            return True
        return False


HUB = Hub()

# --------------------------------------------------------------------------
# MCP 服务
# --------------------------------------------------------------------------
mcp = MCPServer(
    "phone-control",
    instructions=(
        "这是一台真实安卓手机（vivo，非 root）。所有工具都要等手机端取指令并回结果，"
        "单个操作通常 1~4 秒，超时会返回 ok=false。\n"
        "坐标一律用 0-1000 的相对比例（左上角 0,0，右下角 1000,1000），由服务端换算成像素。\n"
        "建议流程：先 phone_status 看是否在线和屏幕尺寸，再 phone_screenshot 看清界面，"
        "然后 phone_tap 点击目标，再截屏确认。不要盲目连点。"
    ),
)


async def _run(action: str, args: Dict[str, Any], timeout: float = DEFAULT_TIMEOUT) -> list:
    res = await HUB.submit(action, args, timeout)
    if res.get("ok") and res.get("image_b64"):
        img = base64.b64decode(res["image_b64"])
        note = res.get("output") or "已截屏"
        return [
            TextContent(type="text", text=note),
            ImageContent(type="image", data=base64.b64encode(img).decode(),
                         mimeType=res.get("image_mime") or "image/png"),
        ]
    if res.get("ok"):
        text = res.get("output")
        if not text:
            text = json.dumps(res, ensure_ascii=False)
        return [TextContent(type="text", text=text)]
    return [TextContent(type="text", text="失败：" + str(res.get("error") or res.get("output") or "未知原因"))]


@mcp.tool()
async def phone_status() -> list:
    """查看手机是否在线、屏幕分辨率、当前前台应用、安卓版本。任何操作前先调它。"""
    if not HUB.online:
        return [TextContent(type="text", text=(
            "手机端离线。需要在手机上打开 Termux 运行：python phone_agent.py，"
            "看到『已连上云端』后再试。"))]
    d = HUB.device
    age = int(time.time() - HUB.last_seen)
    return [TextContent(type="text", text=(
        f"手机在线（{age} 秒前有过心跳）\n"
        f"型号：{d.get('model', '未知')}\n"
        f"安卓：{d.get('android', '未知')}\n"
        f"屏幕：{d.get('width', '?')}x{d.get('height', '?')} 像素\n"
        f"前台应用：{d.get('focus', '未知')}\n"
        f"输入法可用性：{d.get('ime', '未知')}"))]


@mcp.tool()
async def phone_screenshot() -> list:
    """截取手机当前屏幕，返回图片。看清界面后再决定点哪里。"""
    return await _run("screenshot", {}, timeout=DEFAULT_TIMEOUT + 10)


@mcp.tool()
async def phone_tap(x: int, y: int) -> list:
    """点击屏幕。x、y 用 0-1000 的相对比例：左上角是 (0,0)，右下角是 (1000,1000)。

    例如屏幕正中间点一下就是 x=500, y=500。
    点完建议再 phone_screenshot 确认有没有生效。
    """
    return await _run("tap", {"x": int(x), "y": int(y)})


@mcp.tool()
async def phone_swipe(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> list:
    """滑动屏幕，坐标同样用 0-1000 相对比例。
    向下滚动列表：从 (500,750) 滑到 (500,250)；向上翻则反过来。
    """
    return await _run("swipe", {
        "x1": int(x1), "y1": int(y1), "x2": int(x2), "y2": int(y2),
        "duration_ms": max(50, int(duration_ms)),
    })


@mcp.tool()
async def phone_input(text: str) -> list:
    """往当前输入框里打字（先点到输入框再调它）。中文需要手机装了 ADBKeyboard 输入法，服务端会自动判断。"""
    return await _run("input", {"text": text}, timeout=DEFAULT_TIMEOUT + 10)


@mcp.tool()
async def phone_key(key: str) -> list:
    """按一个物理/系统键。key 只能是：back、home、recent、enter、delete、volume_up、volume_down、power、wakeup、menu。"""
    return await _run("key", {"key": key})


@mcp.tool()
async def phone_open_app(name: str) -> list:
    """按名字打开一个已安装的 App，比如 "微信"、"抖音"、"设置"、"bilibili"。会用包名模糊匹配。"""
    return await _run("open_app", {"name": name})


@mcp.tool()
async def phone_shell(command: str) -> list:
    """在手机 shell 里执行一条 adb shell 命令，用于上面工具覆盖不到的场景（比如查电量、查包名）。

    例：dumpsys battery | grep level
    不要执行 rm、格式化、卸载之类破坏性命令。
    """
    return await _run("shell", {"cmd": command}, timeout=DEFAULT_TIMEOUT + 10)


@mcp.tool()
async def phone_dump_ui(max_nodes: int = 300) -> list:
    """读取当前前台页面的无障碍控件树，包括文字、描述、资源 ID、坐标、可点击和输入焦点。"""
    return await _run("dump_ui", {"max_nodes": max(20, min(int(max_nodes), 800))}, timeout=DEFAULT_TIMEOUT + 10)


@mcp.tool()
async def phone_find_and_click(
    text: str = "",
    content_description: str = "",
    resource_id: str = "",
    class_name: str = "",
    exact: bool = False,
    clickable_only: bool = False,
    timeout_ms: int = 0,
) -> list:
    """按文字、内容描述、资源 ID 或类名查找控件并点击。可设置 timeout_ms 等待页面出现。"""
    args = {
        "text": text,
        "content_description": content_description,
        "resource_id": resource_id,
        "class_name": class_name,
        "exact": exact,
        "clickable_only": clickable_only,
        "timeout_ms": max(0, min(int(timeout_ms), 15000)),
    }
    return await _run("find_and_click", args, timeout=DEFAULT_TIMEOUT + 15)


@mcp.tool()
async def phone_wait_for(
    text: str = "",
    package: str = "",
    resource_id: str = "",
    exact: bool = False,
    timeout_ms: int = 5000,
) -> list:
    """等待指定文字、包名或资源 ID 出现在当前页面，用于点击后确认页面切换。"""
    args = {
        "text": text,
        "package": package,
        "resource_id": resource_id,
        "exact": exact,
        "timeout_ms": max(500, min(int(timeout_ms), 15000)),
    }
    return await _run("wait_for", args, timeout=DEFAULT_TIMEOUT + 15)


# --------------------------------------------------------------------------
# 手机侧 HTTP 接口
# --------------------------------------------------------------------------
def _auth(request: Request) -> bool:
    tok = request.headers.get("x-bridge-token") or request.query_params.get("token") or ""
    return tok == BRIDGE_TOKEN


async def bridge_poll(request: Request) -> JSONResponse:
    if not _auth(request):
        return JSONResponse({"error": "bad token"}, status_code=401)
    HUB.last_seen = time.time()
    cmd = HUB.take()
    body: Dict[str, Any] = {"cmd": cmd}
    if not HUB.device:
        body["need_device"] = True
    return JSONResponse(body)


async def bridge_report(request: Request) -> JSONResponse:
    if not _auth(request):
        return JSONResponse({"error": "bad token"}, status_code=401)
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "bad json"}, status_code=400)
    ok = HUB.finish(payload)
    return JSONResponse({"accepted": ok})


async def health(request: Request) -> JSONResponse:
    return JSONResponse({
        "ok": True,
        "phone_online": HUB.online,
        "last_seen_sec": round(time.time() - HUB.last_seen, 1) if HUB.last_seen else None,
        "pending": len(HUB.pending),
        "device": HUB.device,
    })


# --------------------------------------------------------------------------
# 组装
# --------------------------------------------------------------------------
# 云端部署的域名不是 localhost，SDK 默认的 DNS rebinding 保护会把 Host 判为非法（421）。
# 这里显式关掉该校验：外部访问靠 /bridge/* 的 BRIDGE_TOKEN 与随机域名兜底。
try:
    from mcp.server.transport_security import TransportSecuritySettings

    _SEC = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    app = mcp.streamable_http_app(transport_security=_SEC)
except Exception as _e:  # 老版本 SDK 不支持该参数时退回默认
    print(f"[bridge] transport_security 参数不可用，使用默认：{_e}")
    app = mcp.streamable_http_app()
app.router.routes.insert(0, Route("/bridge/poll", bridge_poll, methods=["GET", "POST"]))
app.router.routes.insert(0, Route("/bridge/report", bridge_report, methods=["POST"]))
app.router.routes.insert(0, Route("/health", health, methods=["GET"]))


if __name__ == "__main__":
    import uvicorn

    port = _envint("PORT", 8000)
    print(f"[bridge] MCP   : http://0.0.0.0:{port}/mcp")
    print(f"[bridge] 手机端: http://<你的公网地址>:{port}/bridge/poll")
    print(f"[bridge] token : {BRIDGE_TOKEN}")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")

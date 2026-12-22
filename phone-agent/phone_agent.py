#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
手机端执行器（在 Termux 里跑）
==============================
它做一件很简单的事：不停地问云端"有活吗"，有活就在本机用 adb 干，然后把结果交回去。
手机全程只往外发请求，所以 4G 也能用，不需要公网 IP、不需要内网穿透。

准备（只做一次）：
    pkg update -y && pkg install -y python android-tools termux-api
    # 打开 开发者选项 → 无线调试，先"使用配对码配对设备"：
    adb pair 127.0.0.1:<配对端口>      # 输入 6 位配对码
    adb connect 127.0.0.1:<调试端口>   # 配对成功后显示的端口

运行：
    python phone_agent.py --server https://你的服务地址 --token 你的token
    （建议加 nohup 或 termux-wake-lock 让它常驻）
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ADB = shutil.which("adb") or "adb"

# 常用中文名 → 包名，够覆盖日常
APP_ALIAS = {
    "微信": "com.tencent.mm", "wechat": "com.tencent.mm",
    "qq": "com.tencent.mobileqq",
    "抖音": "com.ss.android.ugc.aweme", "douyin": "com.ss.android.ugc.aweme",
    "快手": "com.smile.gifmaker",
    "支付宝": "com.eg.android.AlipayGphone", "alipay": "com.eg.android.AlipayGphone",
    "淘宝": "com.taobao.taobao", "taobao": "com.taobao.taobao",
    "京东": "com.jingdong.app.mall",
    "拼多多": "com.xunmeng.pinduoduo",
    "哔哩哔哩": "tv.danmaku.bili", "b站": "tv.danmaku.bili", "bilibili": "tv.danmaku.bili",
    "微博": "com.sina.weibo",
    "小红书": "com.xingin.xhs",
    "高德": "com.autonavi.minimap", "高德地图": "com.autonavi.minimap",
    "百度地图": "com.baidu.BaiduMap",
    "美团": "com.sankuai.meituan",
    "饿了么": "me.ele",
    "12306": "com.MobileTicket",
    "豆包": "com.larus.nova", "doubao": "com.larus.nova",
    "夸克": "com.quark.browser", "quark": "com.quark.browser",
    "迅雷": "com.xunlei.downloadprovider",
    "设置": "com.android.settings", "settings": "com.android.settings",
    "相机": "com.android.camera", "camera": "com.android.camera",
    "相册": "com.vivo.gallery", "图库": "com.vivo.gallery",
    "电话": "com.android.dialer", "拨号": "com.android.dialer",
    "短信": "com.android.mms", "信息": "com.android.mms",
    "浏览器": "com.vivo.browser", "vivo浏览器": "com.vivo.browser",
    "文件管理": "com.vivo.filemanager",
    "应用商店": "com.bbk.appstore",
    "termux": "com.termux",
    "抖音极速版": "com.ss.android.ugc.aweme.lite",
    "剪映": "com.lemon.lv",
    "QQ浏览器": "com.tencent.mtt",
    "Chrome": "com.android.chrome",
}

KEYMAP = {
    "back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "recent": "KEYCODE_APP_SWITCH",
    "menu": "KEYCODE_MENU", "enter": "KEYCODE_ENTER", "delete": "KEYCODE_DEL",
    "volume_up": "KEYCODE_VOLUME_UP", "volume_down": "KEYCODE_VOLUME_DOWN",
    "power": "KEYCODE_POWER", "wakeup": "KEYCODE_WAKEUP",
}


def sh(cmd: str, timeout: int = 20, binary: bool = False):
    """跑一条本机命令，返回 (rc, out)"""
    try:
        p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout)
        out = p.stdout if binary else p.stdout.decode("utf-8", "replace")
        return p.returncode, out
    except subprocess.TimeoutExpired:
        return 124, (b"" if binary else "命令超时")
    except Exception as e:  # noqa: BLE001
        return 1, (b"" if binary else f"命令出错: {e}")


def compress(data: bytes, max_width: int = 720, quality: int = 65):
    """把 PNG 截图压成小 JPEG。免费托管一般每月只给几 GB 流量，1080 宽的 PNG 一张就 2MB，不压会烧光。"""
    try:
        from io import BytesIO

        from PIL import Image

        img = Image.open(BytesIO(data)).convert("RGB")
        if img.width > max_width:
            img = img.resize((max_width, int(img.height * max_width / img.width)), Image.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception:  # 没装 PIL 就原样发 PNG
        return data, "image/png"


def adb_ok() -> bool:
    rc, out = sh(f"{ADB} devices")
    if rc != 0:
        return False
    for line in str(out).splitlines()[1:]:
        if re.search(r"\bdevice\b\s*$", line.strip()):
            return True
    return False


def adb_reconnect(port: str) -> bool:
    if not port:
        return False
    sh(f"{ADB} connect 127.0.0.1:{port}", timeout=8)
    time.sleep(0.6)
    return adb_ok()


class Phone:
    def __init__(self, adb_port: str = ""):
        self.adb_port = adb_port
        self.size = (1080, 2400)
        self.ime = "未知"
        self.refresh()

    def refresh(self) -> None:
        rc, out = sh(f"{ADB} shell wm size")
        m = re.search(r"(\d+)\s*x\s*(\d+)", str(out))
        if m:
            self.size = (int(m.group(1)), int(m.group(2)))
        rc, out = sh(f"{ADB} shell ime list -s")
        self.ime = "ADBKeyboard" if "adbkeyboard" in str(out).lower() else "系统输入法(仅英文)"

    def device_info(self) -> dict:
        _, model = sh(f"{ADB} shell getprop ro.product.model")
        _, rel = sh(f"{ADB} shell getprop ro.build.version.release")
        _, focus = sh(f"{ADB} shell \"dumpsys window | grep -E 'mCurrentFocus|mFocusedApp' | head -1\"")
        return {
            "model": str(model).strip(),
            "android": str(rel).strip(),
            "width": self.size[0],
            "height": self.size[1],
            "focus": str(focus).strip().split()[-1].strip("}") if focus else "未知",
            "ime": self.ime,
        }

    # 0-1000 → 像素
    def px(self, v: float, axis: str) -> int:
        base = self.size[0] if axis == "x" else self.size[1]
        return max(0, min(base - 1, int(round(v / 1000.0 * base))))

    # ---------------- 各动作 ----------------
    def do(self, action: str, a: dict) -> dict:
        if action == "tap":
            x, y = self.px(a["x"], "x"), self.px(a["y"], "y")
            rc, out = sh(f"{ADB} shell input tap {x} {y}")
            return {"ok": rc == 0, "output": f"已点击 ({x},{y}) 像素" + (f"\n{out}" if out.strip() else "")}

        if action == "swipe":
            x1, y1 = self.px(a["x1"], "x"), self.px(a["y1"], "y")
            x2, y2 = self.px(a["x2"], "x"), self.px(a["y2"], "y")
            rc, out = sh(f"{ADB} shell input swipe {x1} {y1} {x2} {y2} {a.get('duration_ms', 300)}")
            return {"ok": rc == 0, "output": f"已从 ({x1},{y1}) 滑到 ({x2},{y2})"}

        if action == "key":
            k = KEYMAP.get(str(a.get("key", "")).lower())
            if not k:
                return {"ok": False, "output": f"不认识的键：{a.get('key')}"}
            rc, out = sh(f"{ADB} shell input keyevent {k}")
            return {"ok": rc == 0, "output": f"已按键 {a.get('key')}"}

        if action == "input":
            text = str(a.get("text", ""))
            if not text:
                return {"ok": False, "output": "没有要输入的文字"}
            if text.isascii():
                esc = text.replace(" ", "%s").replace("'", "'\\''")
                rc, out = sh(f"{ADB} shell input text '{esc}'", timeout=25)
                if rc == 0:
                    return {"ok": True, "output": "已输入"}
            # 中文走 ADBKeyboard 广播
            if "adbkeyboard" in self.ime.lower():
                payload = urllib.parse.quote(text)
                rc, out = sh(f"{ADB} shell am broadcast -a ADB_INPUT_TEXT --es msg '{text.replace(chr(39), chr(39)+chr(92)+chr(39)+chr(39))}'", timeout=25)
                if rc == 0:
                    return {"ok": True, "output": "已用 ADBKeyboard 输入中文"}
            return {"ok": False, "output": "中文输入需要先装 ADBKeyboard 并切到它：https://github.com/senzhk/ADBKeyBoard/raw/master/ADBKeyboard.apk"}

        if action == "open_app":
            name = str(a.get("name", "")).strip()
            pkg = self._resolve(name)
            if not pkg:
                return {"ok": False, "output": f"没找到叫「{name}」的应用，可以换包名或先 phone_shell 查包名"}
            rc, out = sh(f"{ADB} shell monkey -p {pkg} -c android.intent.category.LAUNCHER 1")
            time.sleep(0.8)
            return {"ok": "No activities found" not in str(out), "output": f"已尝试打开 {name}（{pkg}）"}

        if action == "screenshot":
            rc, data = sh(f"{ADB} exec-out screencap -p", timeout=30, binary=True)
            if rc != 0 or not data or len(data) < 1000:
                return {"ok": False, "output": "截图失败，可能锁屏了"}
            out, mime = compress(data, max_width=720, quality=65)
            return {
                "ok": True,
                "output": f"截屏完成 {self.size[0]}x{self.size[1]}，回传 {len(out)//1024}KB",
                "image_b64": base64.b64encode(out).decode(),
                "image_mime": mime,
            }

        if action == "shell":
            cmd = str(a.get("cmd", ""))
            bad = ("rm ", "mkfs", "format", "uninstall", "reboot", "recovery", "wipe")
            if any(b in cmd for b in bad):
                return {"ok": False, "output": "这条命令被拦下了（含破坏性操作）"}
            rc, out = sh(f"{ADB} shell {cmd}", timeout=25)
            return {"ok": rc == 0, "output": str(out)[:4000] or "(无输出)"}

        return {"ok": False, "output": f"不支持的动作：{action}"}

    def _resolve(self, name: str) -> str:
        if not name:
            return ""
        low = name.lower()
        for k, v in APP_ALIAS.items():
            if k.lower() == low:
                return v
        _, out = sh(f"{ADB} shell pm list packages")
        pkgs = [l.split(":", 1)[1].strip() for l in str(out).splitlines() if ":" in l]
        if name in [p.split(".")[-1] for p in pkgs] or name in pkgs:
            return name
        hits = [p for p in pkgs if low.replace(" ", "") in p.lower()]
        return hits[0] if hits else ""


def http_json(url: str, token: str, payload: dict | None = None, timeout: int = 30):
    data = None
    headers = {"x-bridge-token": token}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["content-type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default=os.environ.get("BRIDGE_SERVER", ""))
    ap.add_argument("--token", default=os.environ.get("BRIDGE_TOKEN", ""))
    ap.add_argument("--adb-port", default=os.environ.get("ADB_PORT", ""))
    ap.add_argument("--interval", type=float, default=1.0)
    a = ap.parse_args()

    if not a.server or not a.token:
        print("缺参数。用法：python phone_agent.py --server https://xxx --token yyy")
        sys.exit(1)
    base = a.server.rstrip("/")
    if not base.endswith("/bridge"):
        pass

    print(f"云端：{base}")
    if not adb_ok():
        print("adb 没连上，尝试重连…")
        if not adb_reconnect(a.adb_port):
            print("⚠ 请先在 Termux 里执行：adb pair 127.0.0.1:<配对端口> 然后 adb connect 127.0.0.1:<调试端口>")
            print("   连上后再重跑本脚本，或加 --adb-port <调试端口> 让它自动重连。")
            sys.exit(2)

    phone = Phone(a.adb_port)
    print(f"adb 已连上，屏幕 {phone.size[0]}x{phone.size[1]}，输入法：{phone.ime}")
    print("已连上云端，开始等指令…（Ctrl+C 退出）")

    dev = phone.device_info()
    http_json(f"{base}/bridge/report", a.token, {"id": "", "device": dev})

    while True:
        try:
            res = http_json(f"{base}/bridge/poll", a.token, timeout=40)
        except Exception as e:  # noqa: BLE001
            print(f"[{time.strftime('%H:%M:%S')}] 连不上云端（{e}），3 秒后重试")
            time.sleep(3)
            continue

        cmd = res.get("cmd")
        if not cmd:
            time.sleep(a.interval)
            if res.get("need_device"):
                http_json(f"{base}/bridge/report", a.token, {"id": "", "device": phone.device_info()})
            continue

        act, args = cmd.get("action"), cmd.get("args") or {}
        print(f"[{time.strftime('%H:%M:%S')}] 收到 {act} {args if act != 'input' else '…'}")
        if not adb_ok():
            adb_reconnect(a.adb_port)
        try:
            out = phone.do(act, args)
        except Exception as e:  # noqa: BLE001
            out = {"ok": False, "output": f"执行异常：{e}"}
        out["id"] = cmd.get("id")
        out["device"] = phone.device_info()
        try:
            http_json(f"{base}/bridge/report", a.token, out, timeout=60)
        except Exception as e:  # noqa: BLE001
            print(f"  结果回传失败：{e}")


if __name__ == "__main__":
    main()

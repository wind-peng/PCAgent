# -*- coding: utf-8 -*-
"""PCAgent v0.3: 让 Muse 能操作这台 Windows 电脑的小软件。

原理和手机的 PhoneAgent 一样: 本软件每 2 秒问一次中间站
(https://dapeng.pythonanywhere.com/pc/poll) 有没有新任务,
有就执行(点鼠标、打字、截屏),做完把结果和截图交回中间站,
Muse 再看截图决定下一步。

用法: 双击 PCAgent.exe,填入中间站口令(和手机那个同一个),
点"开始",窗口不要关。第一次用会把口令存在同目录的 config.json 里。

安全:
- 只有带正确口令的任务才会被执行。
- 本版只做看屏幕、点鼠标、打字;不会自己点"保存""过账""提交"
  "审核""删除"这类会落数据或不可逆的按钮,那些步骤必须由人在电脑前确认。
- 把鼠标移到屏幕左上角会立刻停下当前动作(pyautogui 安全角)。

动作 (job 的 actions 数组, 每项一个 dict, 键 "type"):
- probe: 探查窗口控件树 {"type":"probe","title":"采购入库单","class":"TBuyBill"}
- click: 点坐标 {"type":"click","x":119,"y":384}
- type: 粘贴一段文字(中文可靠) {"type":"type","text":"山东康华"}
- key: 按一个键 {"type":"key","key":"enter"} (enter/tab/down/home/esc 等)
- keytext: 逐字按键打一段文字, 含字母时自动切英文输入法
  {"type":"keytext","text":"26092319M1"}
- hotkey: 组合键 {"type":"hotkey","keys":["ctrl","v"]}
- uifill: 按内部名填表头字段 {"type":"uifill","name":"CctBTypeBuy",
  "text":"山东康华","enter":true} ; 也可用 "field":"供货单位"
- uiselect: 下拉框按文字选值 {"type":"uiselect","field":"运输方式",
  "text":"冷藏运输车"} ; 也可用 "center":[524,264]
- uiclick: 按名字点按钮 {"type":"uiclick","text":"打印"}
  (保存/过账/提交/审核/删除 会被拒绝)
- fillrow: 填明细一行(键盘走完全程, 不用再逐格点):
  {"type":"fillrow","code":"优利特（同型）","batch":"26092319M1",
   "prod":"2026-09-21","exp":"2027-09-20","qty":"2","price":"336",
   "x":119,"y":384}
  顺序: 商品编号(回车)->批号(回车)->生产日期(回车)->有效期至(回车)
  ->数量(回车)->单价(回车)->金额(回车)->下一格。
  "price" 可省: 不填就是单价自动跳出, 只按回车确认; 新产品单价
  不自动出来时才传 price 手填。x/y 只第一行传(点商品编号),
  后面的行由 nextrow 定位, 不用传。
- nextrow: 到下一行商品编号 {"type":"nextrow"}
  (向下箭头到下一行同列, 再按 Home 到行首)
- activate: 按名字把窗口调到前面, 不用看截图
  {"type":"activate","title":"导航图"} 或 {"type":"activate","class":"TfrmBrFace"}
  顶层窗口和子窗口(MDI 导航图/入库单)都能找; 最小化的先恢复。
  用法: 先调千方百剂主窗口到前面, 再调导航图, 再点采购入库单图标。
- open: 打开文件/程序 {"type":"open","path":"..."}
- sleep: 等几秒 {"type":"sleep","seconds":2}
- screenshot: 只截屏 {"type":"screenshot"}

本地接口 (v0.3.3 新增, 供千问的 MCP 服务器调用, 不走中间站):
本机 HTTP 服务, 只监听 127.0.0.1:18791, 不用口令 (本机程序才能连)。
- GET /ping -> {"ok": true, "version": "0.3.3"}
- POST /task {"goal": "...", "actions": [...]} -> 执行完返回
  {"status": "done"/"failed", "note": "...", "screenshot": "<base64 JPEG>"}。
  一次只执行一个任务, 正在执行时再来的 /task 返回 {"status": "busy"}。
- GET /screenshot -> {"screenshot": "<base64 JPEG>"}。
本地接口和中间站轮询共用同一把执行锁, 不会两个任务同时抢鼠标。
程序一打开本地接口就启动, 不用点"开始"。
"""
import base64
import ctypes
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import scrolledtext

import pyautogui
import pyperclip

try:
    import pywinauto  # noqa: F401  # 先导入: 它会确定 COM 线程模式(sys.coinit_flags)
except Exception:
    pass

VERSION = "0.3.4"
DEFAULT_RELAY = "https://dapeng.pythonanywhere.com"
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
POLL_SECONDS = 2.0
# 本地接口 (只本机, 供千问的 MCP 服务器调用, 不走中间站)
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 18791

# 表头字段: 界面标签 -> (内部名, 中心点真实像素, 来自探查 job 274)
FIELD_MAP = {
    "供货单位": ("CctBTypeBuy", (204, 242)),
    "收货仓库": ("CctKTypeIn", (444, 242)),
    "经手人": ("CctEType", (604, 242)),
    "部门": ("CctDType", (764, 242)),
    "审核人": ("CctCheckE", (956, 242)),
    "摘要": ("CctComment", (1204, 242)),
    "附注": ("CctExplain", (1524, 242)),
    "进货单号": ("FBuyInvoice", (216, 264)),
    "单据编号": ("CctBillCode", (1492, 180)),
    "制单人": ("CctBillE", (1855, 180)),
    "整单折扣": ("CpnlHeader0", (1084, 286)),
    "验收": ("FedYS_DHWD", (844, 286)),
}
# 下拉框: 界面标签 -> 中心点真实像素 (TQFXwLabelComBox, 来自探查 job 274)
COMBO_MAP = {
    "运输方式": (524, 264),
    "运输地点": (844, 264),
    "运输单位": (1164, 264),
    "温控方式": (204, 286),
    "温控状态": (524, 286),
}
# 不自动点的按钮 (会落数据或不可逆)
BLOCKED_BUTTONS = ("保存", "过账", "提交", "审核", "删除")


def load_config():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"relay": DEFAULT_RELAY, "token": ""}


def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def http_json(url, payload=None, timeout=30):
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def screenshot_b64():
    img = pyautogui.screenshot()
    w, h = img.size
    if w > 960:
        img = img.resize((960, int(h * 960 / w)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=60)
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------- 常驻工作线程 (UIA 必须在固定的、初始化过 COM 的线程里用) ----------------
# 背景: 本地接口是 ThreadingHTTPServer, 每个请求一个新线程。UIA 是 COM
# 组件, 新线程里不初始化 COM 就调 UIA, 枚举会静默返回空(表现为
# "没找到千方百剂主窗口"), 有时还会让进程直接崩掉。所以所有动作都
# 丢到一个常驻线程里执行: 该线程启动时初始化一次 COM, 之后一直复用,
# 行为和"刚启动后第一个任务"完全一致。

_worker_q = queue.Queue()
_worker_started = False
_worker_lock = threading.Lock()


def _worker_loop():
    try:
        import pythoncom
        # 与 pywinauto 一致: 用 MTA(sys.coinit_flags 由 pywinauto 导入时设定)
        pythoncom.CoInitializeEx(getattr(sys, "coinit_flags", 0))
    except Exception:
        pass
    while True:
        fn, box, ev = _worker_q.get()
        try:
            box["result"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["error"] = e
        finally:
            ev.set()


def _ensure_worker():
    global _worker_started
    with _worker_lock:
        if not _worker_started:
            _worker_started = True
            threading.Thread(target=_worker_loop, daemon=True).start()


def run_on_worker(fn):
    """把 fn 放到常驻工作线程执行并等结果(线程里已经初始化好 COM)。"""
    _ensure_worker()
    box, ev = {}, threading.Event()
    _worker_q.put((fn, box, ev))
    ev.wait()
    if "error" in box:
        raise box["error"]
    return box.get("result")


# ---------------- Win32 窗口查找(不依赖 UIA/COM, 当兜底和 activate 用) ----------------

_user32 = ctypes.windll.user32
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.BringWindowToTop.argtypes = [wintypes.HWND]
_user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetForegroundWindow.restype = wintypes.HWND

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _win_title(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _win_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _win_enum(title_sub=None, class_name=None, top_level=True, parent=0):
    """枚举窗口, 返回 [(hwnd, 标题, 类名)]。
    top_level=True 枚举顶层可见窗口; False 枚举 parent 的所有后代。
    title_sub 按"包含"匹配(不区分大小写), class_name 精确匹配。"""
    hits = []

    def collect(h):
        t = _win_title(h)
        c = _win_class(h)
        if class_name and c != class_name:
            return
        if title_sub and title_sub.lower() not in t.lower():
            return
        hits.append((h, t, c))

    if top_level:
        def cb(h, lp):
            if _user32.IsWindowVisible(h):
                collect(h)
            return True
    else:
        def cb(h, lp):
            collect(h)
            return True

    fn = _WNDENUMPROC(cb)
    if top_level:
        _user32.EnumWindows(fn, 0)
    else:
        _user32.EnumChildWindows(parent, fn, 0)
    return hits


# ---------------- UIA 查找 ----------------

def _uia_foreground():
    """取前台窗口的 UIA 包装; 失败返回 None。"""
    try:
        from pywinauto import Desktop
        import ctypes
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return None
        return Desktop(backend="uia").window(handle=hwnd)
    except Exception:
        return None


def _find_buy_bill(root):
    """在前台窗口里找采购入库单子窗口 TBuyBill; 找不到就用前台窗口本身。"""
    if root is None:
        return None
    t0 = time.time()
    queue = [root]
    seen = set()
    while queue and time.time() - t0 < 10.0:
        el = queue.pop(0)
        try:
            eid = el.element_info.handle
        except Exception:
            eid = id(el)
        if eid in seen:
            continue
        seen.add(eid)
        try:
            if (el.class_name() or "") == "TBuyBill":
                return el
        except Exception:
            pass
        try:
            for ch in el.children():
                queue.append(ch)
        except Exception:
            pass
    return root


def _bfs(root, timeout=10.0):
    """广度优先遍历控件树, 逐个让出控件。"""
    t0 = time.time()
    queue = [root]
    seen = set()
    while queue and time.time() - t0 < timeout:
        el = queue.pop(0)
        try:
            eid = el.element_info.handle
        except Exception:
            eid = id(el)
        if eid in seen:
            continue
        seen.add(eid)
        yield el
        try:
            for ch in el.children():
                queue.append(ch)
        except Exception:
            pass


def _center(el):
    try:
        rr = el.rectangle()
        return ((rr.left + rr.right) // 2, (rr.top + rr.bottom) // 2)
    except Exception:
        return None


def _find_field(root, name, expect_center):
    """找表头字段 Pane: 先按内部名, 找不到再按离期望中心最近的。"""
    best = None
    best_d = None
    for el in _bfs(root):
        try:
            if (el.class_name() or "") not in ("TQFGLabelBtnEdit", "TQFGLabelEdit"):
                continue
            if (el.window_text() or "").strip() == name:
                return el
            c = _center(el)
            if c is not None and expect_center is not None:
                d = abs(c[0] - expect_center[0]) + abs(c[1] - expect_center[1])
                if best_d is None or d < best_d:
                    best_d = d
                    best = el
        except Exception:
            continue
    if best is not None and best_d is not None and best_d <= 80:
        return best
    return None


def _find_combo(root, expect_center):
    """找下拉框 TQFXwLabelComBox: 离期望中心最近的。"""
    best = None
    best_d = None
    for el in _bfs(root):
        try:
            if (el.class_name() or "") != "TQFXwLabelComBox":
                continue
            c = _center(el)
            if c is None:
                continue
            d = abs(c[0] - expect_center[0]) + abs(c[1] - expect_center[1])
            if best_d is None or d < best_d:
                best_d = d
                best = el
        except Exception:
            continue
    if best is not None and best_d is not None and best_d <= 80:
        return best
    return None


def _find_button(root, text):
    """按名字找按钮 (TQFXwBitBtn, 名字完全相等优先, 其次包含)。"""
    contains = None
    for el in _bfs(root):
        try:
            if (el.class_name() or "") != "TQFXwBitBtn":
                continue
            nm = (el.window_text() or "").strip()
            if nm == text:
                return el
            if contains is None and text and text in nm:
                contains = el
        except Exception:
            continue
    return contains


def _grid_details(root):
    """明细表控件 TQFVchGridClass 的详细属性: 标识、框架、是否支持
    GridPattern / TablePattern / LegacyIAccessible。"""
    try:
        grid = None
        for el in _bfs(root):
            try:
                if "Grid" in (el.class_name() or ""):
                    grid = el
                    break
            except Exception:
                continue
        if grid is None:
            return "明细表控件: 没找到 TQFVchGridClass"
        info = grid.element_info
        lines = ["明细表控件详情:"]
        lines.append("  类名: %s" % (grid.class_name() or ""))
        try:
            lines.append("  AutomationId: %s" % (getattr(info, "automation_id", "") or ""))
        except Exception:
            pass
        try:
            lines.append("  FrameworkId: %s" % (getattr(info, "framework_id", "") or ""))
        except Exception:
            pass
        try:
            lines.append("  句柄: %s" % info.handle)
        except Exception:
            pass
        try:
            rr = grid.rectangle()
            lines.append("  区域: (%d,%d)-(%d,%d)" % (rr.left, rr.top, rr.right, rr.bottom))
        except Exception:
            pass
        for pname, attr in (("GridPattern", "iface_grid"),
                            ("TablePattern", "iface_table"),
                            ("LegacyIAccessible", "iface_legacy_iaccessible")):
            try:
                getattr(grid, attr)
                lines.append("  %s: 支持" % pname)
            except Exception:
                lines.append("  %s: 不支持" % pname)
        return "\n".join(lines)
    except Exception as e:
        return "明细表控件详情: 失败 %s" % e


# ---------------- 输入法 ----------------

def _ime_is_chinese():
    """前台窗口的输入法是不是中文状态: True 中文 / False 英文 / None 不知道。"""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        imm32 = ctypes.windll.imm32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        himc = imm32.ImmGetContext(hwnd)
        if not himc:
            return None
        try:
            conv = ctypes.c_ulong(0)
            sent = ctypes.c_ulong(0)
            if imm32.ImmGetConversionStatus(himc, ctypes.byref(conv), ctypes.byref(sent)):
                return bool(conv.value & 0x0001)  # IME_CMODE_NATIVE
            return None
        finally:
            imm32.ImmReleaseContext(hwnd, himc)
    except Exception:
        return None


def _ime_ensure_english():
    """切到英文输入法(按 Shift 切换)。返回 True 表示切换过, 调用方打完字要切回。"""
    st = _ime_is_chinese()
    if st is False:
        return False
    # 中文状态, 或查不到(默认当中文) -> 按 Shift 切英文
    pyautogui.press("shift")
    time.sleep(0.3)
    return True


def _type_keys(text, ime_en=False):
    """逐字按键打一段文字 (明细格里粘贴不好使, 只能逐字敲)。
    ime_en 且文字含字母时: 先切英文输入法, 打完再切回中文。"""
    toggled = False
    if ime_en and any("a" <= c <= "z" or "A" <= c <= "Z" for c in text):
        toggled = _ime_ensure_english()
    try:
        for ch in text:
            if len(ch) == 1 and (ch.isalnum() or ch in "-./"):
                pyautogui.press(ch)
            else:
                pyperclip.copy(ch)
                pyautogui.hotkey("ctrl", "v")
            time.sleep(0.05)
    finally:
        if toggled:
            pyautogui.press("shift")
            time.sleep(0.3)
    return "按键输入 %d 字" % len(text)


# ---------------- 探查 ----------------

def probe_controls(title=None, max_items=150, time_budget=25.0, target_class=None, depth_cap=4):
    """Dump the UI Automation control tree of a window (v0.2.1 probe).

    Target: the window whose title contains `title`, or the foreground
    window when title is empty. When `target_class` is given, first
    find the descendant with that class name (e.g. TBuyBill, the
    MDI child form) and dump ITS subtree instead, with a deeper
    walk, so fields nested inside a child form are reached.
    Returns a plain-text summary: one line per visible control:
    TYPE | ClassName | "name" | rect(L,T,R,B) | center(cx,cy).
    UIA first; if it sees almost nothing, also try the classic
    Win32 backend and report that. Capped by item count, text size
    and time so the relay result stays small. Never raises:
    failures become a short message.
    v0.3.0: 末尾附明细表控件 TQFVchGridClass 的详细属性
    (AutomationId / FrameworkId / GridPattern / TablePattern /
    LegacyIAccessible)。
    """
    import time
    t0 = time.time()
    try:
        from pywinauto import Desktop
    except Exception as e:
        return "探查失败: pywinauto 不可用: %s" % e
    try:
        desk = Desktop(backend="uia")
        target = None
        if title:
            try:
                for w in desk.windows():
                    try:
                        wt = w.window_text() or ""
                    except Exception:
                        wt = ""
                    if title.lower() in wt.lower():
                        target = w
                        break
            except Exception:
                target = None
            if target is None:
                # UIA 枚举不到时用 Win32 兜底定位句柄, 再用 UIA 包一层
                for h, t, c in _win_enum(title_sub=title, top_level=True):
                    try:
                        target = desk.window(handle=h)
                        break
                    except Exception:
                        target = None
            if target is None:
                return "探查: 没找到标题含「%s」的窗口" % title
        else:
            import ctypes
            hwnd = ctypes.windll.user32.GetForegroundWindow()
            if not hwnd:
                return "探查: 取不到前台窗口"
            target = desk.window(handle=hwnd)
        if target_class:
            # MDI child forms are not top-level windows: search down
            # from the target window for the first descendant whose
            # class name matches, then dump that subtree.
            found = None
            queue = [target]
            seen = set()
            while queue and time.time() - t0 < 15.0:
                el = queue.pop(0)
                try:
                    eid = el.element_info.handle
                except Exception:
                    eid = id(el)
                if eid in seen:
                    continue
                seen.add(eid)
                try:
                    if (el.class_name() or "") == target_class:
                        found = el
                        break
                except Exception:
                    pass
                try:
                    for ch in el.children():
                        queue.append(ch)
                except Exception:
                    pass
            if found is None:
                return "探查: 在窗口里没找到类名「%s」的控件" % target_class
            target = found
            depth_cap = max(depth_cap, 5)
        try:
            wtitle = target.window_text() or ""
            wclass = target.class_name() or ""
            r = target.rectangle()
            wrect = "(%d,%d)-(%d,%d)" % (r.left, r.top, r.right, r.bottom)
            pid = target.process_id()
        except Exception as e:
            return "探查失败: 读窗口信息出错: %s" % e
        lines = ["窗口: 「%s」 %s %s 进程%d" % (wtitle, wclass, wrect, pid)]
        # Breadth-first walk, depth-capped, so one huge tree cannot hang us.
        items = []
        hidden = 0
        queue = [(target, 0)]
        seen = set()
        while queue and len(items) < max_items and time.time() - t0 < time_budget:
            el, depth = queue.pop(0)
            try:
                eid = el.element_info.handle
            except Exception:
                eid = id(el)
            if eid in seen:
                continue
            seen.add(eid)
            if depth > 0:
                try:
                    vis = el.is_visible()
                except Exception:
                    vis = True
                if not vis:
                    hidden += 1
                    continue
                try:
                    ctype = el.element_info.control_type or "?"
                    cname = el.class_name() or ""
                    name = (el.window_text() or "").replace("\n", " ").strip()
                    if len(name) > 30:
                        name = name[:30] + "…"
                    rr = el.rectangle()
                    cx = (rr.left + rr.right) // 2
                    cy = (rr.top + rr.bottom) // 2
                    items.append("%s %s 「%s」 (%d,%d)-(%d,%d) c(%d,%d)"
                                 % (ctype, cname, name, rr.left, rr.top,
                                    rr.right, rr.bottom, cx, cy))
                except Exception:
                    continue
            if depth < depth_cap:
                try:
                    for ch in el.children():
                        queue.append((ch, depth + 1))
                except Exception:
                    pass
        lines.append("UIA: 可见控件 %d 个(另有 %d 个隐藏, 只列前 %d 个, 用时 %.1f 秒)"
                     % (len(items), hidden, max_items, time.time() - t0))
        lines.extend(items)
        if len(items) < 10:
            # UIA sees almost nothing: the app may draw its own controls
            # or expose only classic Win32 ones. Try the win32 backend.
            try:
                wdesk = Desktop(backend="win32")
                import ctypes
                hwnd = ctypes.windll.user32.GetForegroundWindow()
                wtarget = wdesk.window(handle=hwnd)
                witems = []
                for ch in wtarget.descendants():
                    try:
                        cn = ch.class_name() or ""
                        nm = (ch.window_text() or "").replace("\n", " ").strip()
                        if len(nm) > 30:
                            nm = nm[:30] + "…"
                        rr = ch.rectangle()
                        witems.append("%s 「%s」 (%d,%d)-(%d,%d)"
                                      % (cn, nm, rr.left, rr.top, rr.right, rr.bottom))
                    except Exception:
                        continue
                    if len(witems) >= 40:
                        break
                lines.append("Win32: 子控件 %d 个(只列前 40 个)" % len(witems))
                lines.extend(witems)
            except Exception as e:
                lines.append("Win32 后备探查失败: %s" % e)
        # v0.3.0: 明细表控件的详细属性
        try:
            lines.append(_grid_details(target))
        except Exception as e:
            lines.append("明细表控件详情: 失败 %s" % e)
        text = "\n".join(lines)
        if len(text) > 15000:
            text = text[:15000] + "\n…(已截断)"
        return text
    except Exception as e:
        return "探查失败: %s" % e


# ---------------- 新动作: 表头 / 下拉框 / 按钮 ----------------

def _uifill(a):
    """按内部名填表头字段: 点控件中心, 粘贴文字, 需要时按回车。
    收货仓库/经手人填完要按回车值才留住, 所以默认 enter=true。"""
    try:
        name = (a.get("name") or "").strip()
        field = (a.get("field") or "").strip()
        text = a.get("text", "")
        enter = a.get("enter", True)
        expect = None
        if not name and field:
            if field in FIELD_MAP:
                name, expect = FIELD_MAP[field]
            else:
                return "填表头失败: 不认识字段「%s」" % field
        if not name:
            return "填表头失败: 没给 name 或 field"
        if expect is None and field in FIELD_MAP:
            expect = FIELD_MAP[field][1]
        root = _find_buy_bill(_uia_foreground())
        if root is None:
            return "填表头失败: 取不到前台窗口"
        el = _find_field(root, name, expect)
        fallback = False
        if el is None:
            # v0.3.4: UIA 找不到时, 用探查时记录的中心坐标兜底(仅限已知字段)
            if expect is None or not field:
                return "填表头失败: 没找到控件「%s」" % name
            c = expect
            fallback = True
        else:
            c = _center(el)
        if c is None:
            return "填表头失败: 控件「%s」没位置" % name
        pyautogui.click(c[0], c[1])
        time.sleep(0.8)
        pyperclip.copy(text)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.3)
        if enter:
            pyautogui.press("enter")
            time.sleep(1.0)
        if fallback:
            return "填表头 %s=%s (UIA没找到, 按坐标兜底(%d,%d), 请截图确认)" % (
                field or name, text, c[0], c[1])
        return "填表头 %s=%s" % (field or name, text)
    except Exception as e:
        return "填表头失败: %s" % e


def _uiselect(a):
    """下拉框按文字选值: 点开, 粘贴文字, 按回车确认。"""
    try:
        field = (a.get("field") or "").strip()
        text = a.get("text", "")
        center = a.get("center")
        expect = None
        if field:
            if field in COMBO_MAP:
                expect = COMBO_MAP[field]
            else:
                return "选下拉框失败: 不认识字段「%s」" % field
        elif center:
            expect = (int(center[0]), int(center[1]))
        if expect is None:
            return "选下拉框失败: 没给 field 或 center"
        root = _find_buy_bill(_uia_foreground())
        if root is None:
            return "选下拉框失败: 取不到前台窗口"
        el = _find_combo(root, expect)
        fallback = False
        if el is None:
            # v0.3.4: UIA 找不到时, 用 COMBO_MAP 记录的中心坐标兜底
            c = expect
            fallback = True
        else:
            c = _center(el)
        if c is None:
            return "选下拉框失败: 下拉框没位置"
        pyautogui.click(c[0], c[1])
        time.sleep(0.8)
        pyperclip.copy(text)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.3)
        pyautogui.press("enter")
        time.sleep(1.0)
        if fallback:
            return "选下拉框 %s=%s (UIA没找到, 按坐标兜底(%d,%d), 请截图确认)" % (
                field or expect, text, c[0], c[1])
        return "选下拉框 %s=%s" % (field or expect, text)
    except Exception as e:
        return "选下拉框失败: %s" % e


def _uiclick(a):
    """按名字点按钮。保存/过账/提交/审核/删除不自动点。"""
    try:
        text = (a.get("text") or "").strip()
        if not text:
            return "点按钮失败: 没给 text"
        for bad in BLOCKED_BUTTONS:
            if bad in text:
                return "拒绝: 不自动点「%s」" % text
        root = _uia_foreground()
        if root is None:
            return "点按钮失败: 取不到前台窗口"
        el = _find_button(root, text)
        if el is None:
            # 按钮可能在主窗口里, 而前台是子窗口: 到桌面级再找一遍
            try:
                from pywinauto import Desktop
                for w in Desktop(backend="uia").windows():
                    el = _find_button(w, text)
                    if el is not None:
                        break
            except Exception:
                pass
        if el is None:
            return "点按钮失败: 没找到按钮「%s」" % text
        try:
            el.click()
        except Exception:
            c = _center(el)
            if c is None:
                return "点按钮失败: 按钮「%s」没位置" % text
            pyautogui.click(c[0], c[1])
        time.sleep(0.8)
        return "点按钮「%s」" % text
    except Exception as e:
        return "点按钮失败: %s" % e


# ---------------- 新动作: 明细行 ----------------

def _fillrow(a):
    """填明细一行 (键盘走完全程):
    商品编号(回车)->批号(回车)->生产日期(回车)->有效期至(回车)
    ->数量(回车)->单价(回车)->金额(回车)->下一格。
    price 可省: 不传就是单价自动跳出, 只按回车确认; 新产品单价
    不自动出来时才传 price 手填。x/y 只第一行传 (点商品编号),
    后面的行由 nextrow 定位, 不用传。"""
    try:
        notes = []
        x, y = a.get("x"), a.get("y")
        if x is not None and y is not None:
            pyautogui.click(int(x), int(y))
            notes.append("点商品编号(%s,%s)" % (x, y))
            time.sleep(1.5)
        code = a.get("code", "")
        if code:
            pyperclip.copy(code)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.3)
            notes.append("商品编号 %s" % code)
        pyautogui.press("enter")
        time.sleep(3.0)  # 等商品查出来 (名称/规格/厂家/数量/单价自动填)
        notes.append("回车->批号")
        batch = a.get("batch", "")
        if batch:
            _type_keys(batch, ime_en=True)
            notes.append("批号 %s" % batch)
        pyautogui.press("enter")
        time.sleep(0.8)
        notes.append("回车->生产日期")
        prod = a.get("prod", "")
        if prod:
            _type_keys(prod)
            notes.append("生产日期 %s" % prod)
        pyautogui.press("enter")
        time.sleep(0.8)
        notes.append("回车->有效期至")
        exp = a.get("exp", "")
        if exp:
            _type_keys(exp)
            notes.append("有效期至 %s" % exp)
        pyautogui.press("enter")
        time.sleep(0.8)
        notes.append("回车->数量")
        qty = a.get("qty", "")
        if qty:
            _type_keys(str(qty))
            notes.append("数量 %s" % qty)
        pyautogui.press("enter")
        time.sleep(0.8)
        notes.append("回车->单价")
        price = a.get("price", "")
        if price not in ("", None):
            _type_keys(str(price))
            notes.append("单价 %s(手填)" % price)
        pyautogui.press("enter")
        time.sleep(0.8)
        notes.append("回车->金额")
        pyautogui.press("enter")
        time.sleep(0.8)
        notes.append("回车->下一格")
        return "填一行: " + "; ".join(notes)
    except Exception as e:
        return "填一行失败: %s" % e


def _nextrow(a):
    """到下一行商品编号: 向下箭头到下一行同列, 再按 Home 到行首。"""
    try:
        pyautogui.press("down")
        time.sleep(0.5)
        pyautogui.press("home")
        time.sleep(0.5)
        return "下一行: 向下+Home"
    except Exception as e:
        return "下一行失败: %s" % e


def _activate(a):
    """按名字把窗口调到前面, 不用看截图(v0.3.4: 改用 Win32 API, 不依赖 UIA/COM)。
    title 含文字 或 class 等于类名。顶层窗口和子窗口(MDI 导航图/入库单)都能找。
    先按标题找千方百剂主窗口, 再在主窗口的后代里按 class/标题找子窗口;
    找不到子窗口再到顶层窗口里找一遍。
    主窗口调出来后直接最大化, 这样坐标才对得上;
    只有被最小化了才恢复, 最大化的不动它。"""
    try:
        title = (a.get("title") or "").strip()
        cls = (a.get("class") or "").strip()
        if not title and not cls:
            return "调窗口失败: 没给 title 或 class"
        # 1) 找千方百剂主窗口: 顶层窗口里类名 TfrmMainClient, 或标题含"千方百剂"
        main = None
        cands = _win_enum(class_name="TfrmMainClient", top_level=True)
        if not cands:
            cands = _win_enum(title_sub="千方百剂", top_level=True)
        if cands:
            main = cands[0]
        if main is None:
            return "调窗口失败: 没找到千方百剂主窗口(程序可能没开)"
        mh, mt, mc = main
        # 2) 目标就是主窗口本身
        is_main = (cls == "TfrmMainClient") or (bool(title) and "千方百剂" in title and not cls)
        hwnd, wtitle = None, title
        if is_main:
            hwnd, wtitle = mh, mt
        else:
            # 3) 目标是子窗口: 先在主窗口后代里找(class 优先, 再标题包含)
            if cls:
                cands = _win_enum(class_name=cls, top_level=False, parent=mh)
                if cands:
                    hwnd, wtitle = cands[0][0], cands[0][1]
            if hwnd is None and title:
                cands = _win_enum(title_sub=title, top_level=False, parent=mh)
                if cands:
                    hwnd, wtitle = cands[0][0], cands[0][1]
            # 4) 再在顶层窗口里找一遍(入库单可能是独立顶层窗口)
            if hwnd is None and title:
                cands = _win_enum(title_sub=title, top_level=True)
                if cands:
                    hwnd, wtitle = cands[0][0], cands[0][1]
        if hwnd is None:
            return "调窗口失败: 没找到「%s%s」" % (title, (" class=" + cls) if cls else "")
        # 5) 只能动根窗口(子窗口最大化会变怪); 最小化的先恢复
        root = _user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT
        if _user32.IsIconic(root):
            _user32.ShowWindow(root, 9)  # SW_RESTORE
            time.sleep(0.3)
        try:
            _user32.ShowWindow(root, 3)  # SW_MAXIMIZE: 主窗口最大化, 坐标才对得上
            time.sleep(0.3)
        except Exception:
            pass
        _user32.BringWindowToTop(root)
        _user32.SetForegroundWindow(root)
        time.sleep(0.3)
        if hwnd != root:
            _user32.BringWindowToTop(hwnd)
            _user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)
        try:
            rr = wintypes.RECT()
            _user32.GetWindowRect(root, ctypes.byref(rr))
            return "调窗口到前面「%s」(%d,%d)-(%d,%d)" % (
                wtitle or title or cls, rr.left, rr.top, rr.right, rr.bottom)
        except Exception:
            return "调窗口到前面「%s」" % (wtitle or title or cls)
    except Exception as e:
        return "调窗口失败: %s" % e


def do_action(a):
    t = (a.get("type") or "").strip()
    if t == "probe":
        return probe_controls(a.get("title") or None,
                              target_class=a.get("class") or None)
    if t == "uifill":
        return _uifill(a)
    if t == "uiselect":
        return _uiselect(a)
    if t == "uiclick":
        return _uiclick(a)
    if t == "fillrow":
        return _fillrow(a)
    if t == "nextrow":
        return _nextrow(a)
    if t == "activate":
        return _activate(a)
    if t == "keytext":
        return _type_keys(a.get("text", ""), ime_en=bool(a.get("ime_en", True)))
    if t == "click":
        pyautogui.click(int(a.get("x", 0)), int(a.get("y", 0)))
        return "点击(%s,%s)" % (a.get("x"), a.get("y"))
    if t == "type":
        text = a.get("text", "")
        pyperclip.copy(text)  # 中文用粘贴,比逐字敲可靠
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.3)
        return "输入 %d 字" % len(text)
    if t == "key":
        pyautogui.press(str(a.get("key", "enter")))
        return "按键 %s" % a.get("key")
    if t == "hotkey":
        keys = [str(k) for k in a.get("keys", [])]
        if keys:
            pyautogui.hotkey(*keys)
        return "组合键 %s" % "+".join(keys)
    if t == "open":
        path = a.get("path", "")
        os.startfile(path) if hasattr(os, "startfile") else subprocess.Popen([path])
        return "打开 %s" % path
    if t == "sleep":
        time.sleep(float(a.get("seconds", 1)))
        return "等待 %s 秒" % a.get("seconds")
    if t == "screenshot":
        return "截屏"
    return "未知动作 %s" % t


# ---------------- 执行动作 (relay 任务和本地接口共用) ----------------

# 一次只执行一个任务: relay 任务和本地 /task 共用这把锁, 避免
# 两个任务同时抢鼠标。本地 /task 拿不到锁时直接返回 busy;
# relay 任务拿不到锁时等一会儿 (本地任务一般 1-3 分钟)。
_exec_lock = threading.Lock()


def execute_actions(actions):
    """执行一个动作列表, 返回 (status, note)。调用方先拿 _exec_lock。
    v0.3.4: 整个动作列表放到常驻工作线程里跑(该线程已初始化 COM),
    UIA 查找才会稳定, 不会再出现"第二个任务找不到窗口"。"""
    def _run():
        notes = []
        status = "done"
        try:
            w, h = pyautogui.size()
            notes.append("屏幕 %dx%d" % (w, h))
        except Exception:
            pass
        try:
            for a in actions or []:
                notes.append(do_action(a))
        except Exception as e:
            status = "failed"
            notes.append("出错: %s" % e)
        return status, "; ".join(notes)

    try:
        return run_on_worker(_run)
    except Exception as e:
        return "failed", "动作线程出错: %s" % e


# ---------------- 本地 HTTP 接口 (只 127.0.0.1, 供千问的 MCP 服务器调用) ----------------

class LocalHandler(BaseHTTPRequestHandler):
    """本机 HTTP 接口:
    GET /ping -> {"ok": true, "version": "0.3.3"}
    POST /task {"goal": "...", "actions": [...]} -> 执行完返回
        {"status": "done"/"failed", "note": "...", "screenshot": "<base64>"}。
        正在执行别的任务时返回 {"status": "busy"}。
    GET /screenshot -> {"screenshot": "<base64>"}。
    不用口令, 只监听 127.0.0.1, 本机程序才能连。
    """
    log_fn = staticmethod(lambda m: None)

    def _send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return None

    def do_GET(self):
        if self.path == "/ping":
            self._send_json({"ok": True, "version": VERSION})
        elif self.path == "/screenshot":
            try:
                shot = screenshot_b64()
            except Exception as e:
                self._send_json({"error": "截屏失败: %s" % e}, 500)
                return
            self._send_json({"screenshot": shot})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path != "/task":
            self._send_json({"error": "not found"}, 404)
            return
        data = self._read_json()
        if data is None:
            self._send_json({"error": "bad json"}, 400)
            return
        if not _exec_lock.acquire(blocking=False):
            self._send_json({"status": "busy"})
            return
        try:
            goal = (data.get("goal") or "").strip()
            self.log_fn("本地任务: %s" % goal)
            status, note = execute_actions(data.get("actions") or [])
            try:
                shot = screenshot_b64()
            except Exception as e:
                shot = ""
                note += "; 截屏失败: %s" % e
            self._send_json({"status": status, "note": note, "screenshot": shot})
            self.log_fn("本地任务完成(%s)" % status)
        finally:
            _exec_lock.release()

    def log_message(self, fmt, *args):
        # 不往 stderr 刷 HTTP 日志, 安静点
        pass


class LocalServer:
    """本机 HTTP 接口服务器线程。"""

    def __init__(self, log):
        self.log = log
        self.httpd = None
        self.thread = None

    def start(self):
        try:
            LocalHandler.log_fn = staticmethod(self.log)
            self.httpd = ThreadingHTTPServer((LOCAL_HOST, LOCAL_PORT), LocalHandler)
            self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
            self.thread.start()
            self.log("本地接口已启动: http://%s:%d (只本机, 供千问调用)" % (LOCAL_HOST, LOCAL_PORT))
        except Exception as e:
            self.log("本地接口启动失败: %s" % e)

    def stop(self):
        try:
            if self.httpd:
                self.httpd.shutdown()
        except Exception:
            pass


class Agent:
    def __init__(self, relay, token, log):
        self.relay = relay.rstrip("/")
        self.token = token
        self.log = log
        self.running = False
        self.thread = None

    def start(self):
        if self.running:
            return
        self.running = True
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False

    def loop(self):
        self.log("已开始,每 %s 秒问一次中间站" % POLL_SECONDS)
        while self.running:
            try:
                data = http_json("%s/pc/poll?token=%s" % (self.relay, self.token), timeout=10)
                job = data.get("job")
                if job:
                    self.run_job(job)
            except Exception as e:
                self.log("问中间站失败: %s" % e)
            for _ in range(int(POLL_SECONDS * 10)):
                if not self.running:
                    return
                time.sleep(0.1)
        self.log("已停止")

    def run_job(self, job):
        jid = job.get("id")
        self.log("接到任务 #%s: %s" % (jid, job.get("goal", "")))
        # 和本地 /task 共用一把锁: 本地任务在跑时这里等着, 不抢鼠标
        with _exec_lock:
            status, note = execute_actions(job.get("actions") or [])
            try:
                shot = screenshot_b64()
            except Exception as e:
                shot = ""
                note += "; 截屏失败: %s" % e
        last_err = None
        for attempt in range(3):
            try:
                http_json("%s/pc/result" % self.relay, {
                    "token": self.token, "job_id": jid, "status": status,
                    "note": note, "screenshot": shot,
                }, timeout=30)
                self.log("任务 #%s 已交回(%s)" % (jid, status))
                return
            except Exception as e:
                last_err = e
                time.sleep(5)
        self.log("交结果失败(已试3次): %s" % last_err)


def main():
    cfg = load_config()
    root = tk.Tk()
    root.title("PCAgent v%s" % VERSION)
    root.geometry("520x420")
    msgs = queue.Queue()

    def log(m):
        msgs.put("%s %s" % (time.strftime("%H:%M:%S"), m))

    tk.Label(root, text="中间站地址:").pack(anchor="w", padx=10, pady=(10, 0))
    relay_e = tk.Entry(root, width=60)
    relay_e.insert(0, cfg.get("relay", DEFAULT_RELAY))
    relay_e.pack(padx=10, fill="x")
    tk.Label(root, text="口令(和手机那个同一个):").pack(anchor="w", padx=10, pady=(10, 0))
    token_e = tk.Entry(root, width=60)
    token_e.insert(0, cfg.get("token", ""))
    token_e.pack(padx=10, fill="x")
    status = tk.Label(root, text="未开始", fg="gray")
    status.pack(anchor="w", padx=10, pady=(10, 0))
    tk.Label(root, text="本地接口: http://127.0.0.1:18791 (只本机, 千问用)",
             fg="gray").pack(anchor="w", padx=10)
    text = scrolledtext.ScrolledText(root, height=12)
    text.pack(padx=10, pady=10, fill="both", expand=True)
    agent = Agent(cfg.get("relay", DEFAULT_RELAY), cfg.get("token", ""), log)
    # 本地接口一打开就启动, 不用点"开始", 供千问的 MCP 服务器调用
    local = LocalServer(log)
    local.start()

    def pump():
        while True:
            try:
                m = msgs.get_nowait()
            except queue.Empty:
                break
            text.insert("1.0", m + "\n")
        root.after(300, pump)

    def on_start():
        relay = relay_e.get().strip()
        token = token_e.get().strip()
        if not token:
            status.config(text="请先填口令", fg="red")
            return
        save_config({"relay": relay, "token": token})
        agent.relay = relay
        agent.token = token
        agent.start()
        status.config(text="运行中: 每 2 秒问一次中间站,窗口不要关", fg="green")
        start_b.config(state="disabled")
        stop_b.config(state="normal")

    def on_stop():
        agent.stop()
        status.config(text="已停止", fg="gray")
        start_b.config(state="normal")
        stop_b.config(state="disabled")

    btns = tk.Frame(root)
    btns.pack(pady=(0, 10))
    start_b = tk.Button(btns, text="开始", width=12, command=on_start)
    start_b.pack(side="left", padx=5)
    stop_b = tk.Button(btns, text="停止", width=12, command=on_stop, state="disabled")
    stop_b.pack(side="left", padx=5)
    root.after(300, pump)
    root.mainloop()


if __name__ == "__main__":
    main()

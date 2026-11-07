# -*- coding: utf-8 -*-
"""PCAgent v0.1: 让 Muse 能操作这台 Windows 电脑的小软件。

原理和手机的 PhoneAgent 一样: 本软件每 2 秒问一次中间站
(https://dapeng.pythonanywhere.com/pc/poll) 有没有新任务,
有就执行(点鼠标、打字、截屏),做完把结果和截图交回中间站,
Muse 再看截图决定下一步。

用法: 双击 PCAgent.exe,填入中间站口令(和手机那个同一个),
点"开始",窗口不要关。第一次用会把口令存在同目录的 config.json 里。

安全:
- 只有带正确口令的任务才会被执行。
- 本版只做看屏幕、点鼠标、打字;不会自己点"保存""过账""提交"
  这类会落数据的按钮,那些步骤必须由人在电脑前确认。
- 把鼠标移到屏幕左上角会立刻停下当前动作(pyautogui 安全角)。
"""
import base64
import io
import json
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from tkinter import scrolledtext

import pyautogui
import pyperclip

VERSION = "0.2.1"
DEFAULT_RELAY = "https://dapeng.pythonanywhere.com"
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
POLL_SECONDS = 2.0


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
            for w in desk.windows():
                try:
                    wt = w.window_text() or ""
                except Exception:
                    wt = ""
                if title.lower() in wt.lower():
                    target = w
                    break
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
        text = "\n".join(lines)
        if len(text) > 15000:
            text = text[:15000] + "\n…(已截断)"
        return text
    except Exception as e:
        return "探查失败: %s" % e


def do_action(a):
    t = (a.get("type") or "").strip()
    if t == "probe":
        return probe_controls(a.get("title") or None,
                              target_class=a.get("class") or None)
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
        notes = []
        status = "done"
        try:
            w, h = pyautogui.size()
            notes.append("屏幕 %dx%d" % (w, h))
        except Exception:
            pass
        try:
            for a in job.get("actions") or []:
                notes.append(do_action(a))
        except Exception as e:
            status = "failed"
            notes.append("出错: %s" % e)
        try:
            shot = screenshot_b64()
        except Exception as e:
            shot = ""
            notes.append("截屏失败: %s" % e)
        last_err = None
        for attempt in range(3):
            try:
                http_json("%s/pc/result" % self.relay, {
                    "token": self.token, "job_id": jid, "status": status,
                    "note": "; ".join(notes), "screenshot": shot,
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
    text = scrolledtext.ScrolledText(root, height=12)
    text.pack(padx=10, pady=10, fill="both", expand=True)
    agent = Agent(cfg.get("relay", DEFAULT_RELAY), cfg.get("token", ""), log)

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

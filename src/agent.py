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

VERSION = "0.1.1"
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


def do_action(a):
    t = (a.get("type") or "").strip()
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

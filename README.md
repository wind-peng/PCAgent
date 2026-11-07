# PCAgent v0.3.3

让 Muse 能操作这台 Windows 电脑的小软件。

## 原理

和手机的 PhoneAgent 一样：本软件每 2 秒问一次中间站
`https://dapeng.pythonanywhere.com/pc/poll` 有没有新任务，
有就执行（点鼠标、打字、截屏），做完把结果和截图交回中间站，
Muse 再看截图决定下一步。

## 安装

1. 下载 `PCAgent.exe`，放在一个固定文件夹里（比如桌面新建一个 `PCAgent` 文件夹）。
2. 双击打开，填入中间站口令（和手机 PhoneAgent 那个同一个口令），点“开始”。
3. 窗口不要关，电脑不要锁屏、不要休眠。

## 能做的事

- 截屏发回给 Muse 看
- 点鼠标（按屏幕坐标）
- 打字（中文用粘贴，比较可靠）
- 按键、组合键、打开软件、等待
- 按内部名填表头（uifill）、按文字选下拉框（uiselect）、按名字点按钮（uiclick）
- 填明细行（fillrow）、到下一行（nextrow）、把窗口调到前面（activate）
- 探查窗口控件树（probe）

## 不做的事

- 不会自己点“保存”“过账”“提交”“审核”“删除”这类会落数据的按钮，那些步骤必须由人在电脑前确认。
- 把鼠标移到屏幕左上角会立刻停下当前动作。

## 口令

口令存在 `PCAgent.exe` 同目录的 `config.json` 里，第一次填好以后不用再填。

## 本地接口（v0.3.3 新增，千问用）

程序一打开就启动一个只监听本机的 HTTP 接口 `http://127.0.0.1:18791`
（不用口令，本机程序才能连），供千问（通义千问桌面客户端）通过
MCP 服务器直接发任务，不走中间站：

- `GET /ping` → `{"ok": true, "version": "0.3.3"}`
- `POST /task {"goal": "...", "actions": [...]}` → 执行完返回
  `{"status": "done"/"failed", "note": "...", "screenshot": "<base64>"}`；
  正在执行别的任务时返回 `{"status": "busy"}`。
- `GET /screenshot` → `{"screenshot": "<base64>"}`。

千问那边装一个 `pcagent-mcp.exe`（MCP 服务器，STDIO 方式），
在千问里“添加 MCP 服务器”，服务器类型选 STDIO，命令填
`pcagent-mcp.exe` 的完整路径即可。详细步骤见
《千问连 PCAgent 设置说明》。

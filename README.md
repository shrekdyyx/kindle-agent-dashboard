# Kindle Agent Dashboard

把 Windows 桌面上的多个 AI Agent 工具状态做成一块 **墨水屏看板**：服务端只读采集 Agent 状态并渲染成 Kindle 专用的 600×800 灰度 PNG，Kindle 端脚本只负责显示画面和上报触摸坐标。

- 首页：三张 Agent 卡片（运行中 / 待你处理 / 刚完成 / 空闲），一眼知道哪个 Agent 在等你。
- 截屏页：点卡片即可查看对应桌面窗口的实时截屏，支持 **1× 全览 / 2.2× 放大**、刷新、返回；窗口最小化或被遮挡时会先自动还原并置前。
- 触控回传（可选）：在截屏页武装「点窗口」后，点画面可把坐标反算回桌面物理像素并发送一次真实左键点击，方便躺床上用 Kindle 点电脑上的 Agent 会话。
- 电池电量：Kindle 脚本把电量随请求上报，服务端在顶栏画出电量胶囊。
- 全程只读采集；不向外部服务发送任何数据。

> 本项目与 Amazon、Kindle、Orca、DeepSeek、Antigravity 等厂商无关，只是一个个人开源小工具。

![demo home](docs/demo-home.png)
![demo shot](docs/demo-shot.png)

> 上面两张是脚本合成的假数据演示图（`examples/make_demo.py`），不包含真实桌面截图。

## 架构

```
Kindle (KT2 jailbreak / BusyBox sh)          Windows PC (interactive desktop session)
┌───────────────────────────────┐           ┌──────────────────────────────────────────┐
│ kindle/AgentDashboard.sh      │  HTTP     │ server.py  (Python, ThreadingHTTPServer) │
│  - GET /view                  │ ────────▶ │   ├─ collectors.py  只读采集三路 Agent    │
│  - GET /tap?x=..&y=..&batt=.. │ ◀──────── │   ├─ render.py / v2_render.py  PNG 渲染   │
│  - fbink 全屏显示返回的 PNG    │  PNG/头   │   ├─ v2_session.py   页面状态机 + 路由    │
│  - 触摸事件上报坐标            │           │   ├─ v2_windows.py   窗口查找/截屏/唤醒   │
└───────────────────────────────┘           │   ├─ v3_click.py     坐标反算 + 真实点击  │
                                            │   └─ v3_tracker.py   后台「刚完成」追踪   │
                                            └──────────────────────────────────────────┘
```

- **服务端**（`server.py` 等）：在装有 Agent 桌面端的 Windows 电脑上运行，默认监听 `0.0.0.0:8765`。界面逻辑全部在服务端，Kindle 只透传坐标，所以以后改界面/按钮不用重刷脚本。
- **Kindle 端**（`kindle/AgentDashboard.sh`）：针对 Kindle KT2（越狱、带 fbink / lipc / eips 的 BusyBox 环境）的 Scriptlet。启动 `GET /view` 进入看板；每次触摸请求 `GET /tap?x=X&y=Y`；服务端回 `X-Action: exit` 时先刷出退出提示再恢复原生界面。
- **采集源**（`collectors.py`）：每路独立、异常隔离，离线或未安装只显示为未运行，不影响其它两路：
  - Orca：调用本机 `orca` CLI 的只读 JSON 输出；
  - DSH：只读解析本地会话目录中的状态文件；
  - Antigravity：只读本地状态（数据库 / 进程）；
  - 未安装对应工具时该路显示 `未运行` 即可。

## 文件清单

| 路径 | 作用 |
| --- | --- |
| `server.py` | HTTP 服务、快照缓存、日志、后台完成追踪器启动 |
| `collectors.py` | 三路只读采集器 + 汇总 / `state_hash` |
| `render.py` | 600×800 灰度 PNG 基础绘制工具与 v1 兼容页 |
| `v2_image.py` | 截屏图的自适应处理（反色、对比度、缩放裁切） |
| `v2_render.py` | 首页卡片、截屏页（4 按钮）、退出页渲染与命中区域常量 |
| `v2_session.py` | 交互状态机：首页/截屏页、缩放中心、点击回传、唤醒接线 |
| `v2_windows.py` | Win32 窗口枚举、PrintWindow 截屏、还原/置前（`wake_window`） |
| `v3_click.py` | 触控回传坐标反算、置前校验、单次真实左键点击与安全拒绝 |
| `v3_tracker.py` | 每 8 秒轮询，记录「运行中 → 刚完成」跃迁 |
| `kindle/AgentDashboard.sh` | Kindle KT2 端客户端脚本（v2.0.3） |
| `kindle/README.md` | Kindle 端部署与排障说明 |
| `examples/make_demo.py` | 生成 `docs/demo-*.png` 合成演示图 |
| `v2_selftest.py` | 实时服务 HTTP 流程自测（只用 dry-run 点击） |
| `v3_clicktest.py` | 在无害 Tk 测试窗上的真实点击零偏移验收 |
| `v3_tracker_test.py` | 离线「刚完成」跃迁/优先级/TTL 单元测试 |
| `v4_wake_test.py` | 真实窗口最小化/遮挡 → 唤醒并截屏的实测脚本 |
| `start.bat` / `stop.bat` | Windows 后台启动 / 按 PID 停止 |
| `requirements.txt` | Python 依赖 |

## 安装与运行（Windows 服务端）

环境：Windows 10/11，Python 3.10+（开发时用 3.12），且**必须运行在已登录的交互式桌面会话里**（截屏、置前、合成点击都依赖当前桌面；不能作为 Session 0 服务运行）。

```powershell
python -m pip install -r requirements.txt
python server.py --port 8765
```

或者双击 `start.bat` 后台启动（`stop.bat` 停止），然后检查：

```powershell
curl http://localhost:8765/health
# {"ok":true,"service":"kindle-dashboard",...}
```

常用参数 / 环境变量：

| 参数 / 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `--host` / `--port` | `0.0.0.0` / `8765` | 监听地址与端口 |
| `--ttl` | `4.0` | 首页快照缓存秒数 |
| `--tracker-interval` / `KINDLE_TRACKER_INTERVAL` | `8` | 后台完成追踪轮询间隔（夹在 5~10 秒） |
| `--tracker-ttl` / `KINDLE_TRACKER_TTL` | `7200` | 未见过的「刚完成」保留秒数 |
| `ORCA_EXE` | 自动探测 | Orca CLI 可执行文件路径（可选） |
| `DASHBOARD_HOST_LABEL` | `local` | `status.json` 里的主机显示标签 |

### 窗口匹配规则

`v2_windows.py` 顶部的 `RULES` 定义了 Orca / DSH / Antigravity 主窗口的进程名与标题正则；不同安装路径或版本可能不同，按 `if __name__ == "__main__"` 的 `python v2_windows.py` 输出调整即可。

## Kindle 端部署

详见 [`kindle/README.md`](kindle/README.md)。最短流程：

1. 把 `kindle/AgentDashboard.sh` 放到 Kindle 的 `/mnt/us/`（U 盘可见目录）。
2. 设置服务地址（必须）：脚本不再内置任何服务器地址；在启动 Scriptlet 里导出 `AGENT_DASHBOARD_BASE=http://<your-server-host>:8765`，或在启动器中设置同名环境变量。
3. 在 Kindle 书架点击对应 Scriptlet 进入看板；首页点 `[退出]` 恢复原生界面。
4. 触摸坐标若与屏幕不对齐，可在环境变量里用 `AGENT_DASHBOARD_RAW_X_MAX` / `AGENT_DASHBOARD_RAW_Y_MAX` 校准。

## HTTP 接口

| 接口 | 说明 |
| --- | --- |
| `GET /dashboard.png[?force=1]` | v1 兼容概览图（600×800 8-bit 灰度 PNG） |
| `GET /status.json[?force=1]` | 三路结构化状态 + `summary` + `recently_completed` + `tracker` |
| `GET /health` | 存活探针，永远快速返回 200 |
| `GET /view[?batt=&chg=]` | 重置到首页并渲染；记录 Kindle 电量 |
| `GET /tap?x=&y=[&batt=&chg=&dry_run=1]` | 按当前页面命中卡片/按钮并返回新 PNG/响应头 |
| `GET /screenshot.png?agent=orca\|dsh\|antigravity&mode=overview\|zoom\|auto&cx=&cy=&wake=0` | 无状态预览截屏页；默认 `wake=1` 会先唤醒目标窗口，`wake=0` 不唤醒 |

截屏页响应头常用字段：`X-Action`（`render` / `exit`）、`X-Page`、`X-Agent`、`X-Mode`、`X-Zoom-Center`、`X-Zoom-Ratio`、`X-Click-Mode`、`X-Click-Status`（`executed` / `dry_run` / `miss` / `refused`）、`X-Click-Target`、`X-Capture`（`ok` / `minimized` / `not_running` / `hidden` / `capture_failed` 等）、`X-Wake`（`restore+foreground` / `foreground` / `already_foreground` 等）、`X-Batt` / `X-Chg`。

### 页面与操作

- **首页**：三张卡片（Orca / DSH / Antigravity），底部 `[刷新]` `[退出]`。点卡片进入该 Agent 截屏页，同时清除该卡片的「刚完成」未读。
- **截屏页**：默认 `overview`（1× 全览）；点主画面或 `[放大]` 进入 `zoom`（2.2× 放大，以点击点为中心）；底部 4 按钮：`[返回] [放大/还原] [点窗口/取消点] [刷新]`。
- **唤醒**：点卡片、`[刷新]`、预览接口默认都会先把目标窗口从最小化还原并尝试置前，等 250ms 后截屏；若该 Agent 没开窗口则优雅返回占位页。进程名匹配不上时不会强拉窗口。
- **点击回传**：`[点窗口]` 武装后，点画面会按 overview/zoom 的映射换算到目标窗口物理屏幕坐标，校验目标仍存在、未最小化、未锁屏、窗口未移动，然后发送**一次**真实左键点击（`dry_run=1` 只算坐标演练），完成后自动复位只读并重截。窗口没置前成功时会拒绝点击，以免点到别的窗口。
- **安全提示**：本服务无鉴权，且具备置前窗口和（仅当你武装并点击时）合成点击的能力。只应在可信局域网使用，勿暴露到公网；必要时用 Windows 防火墙限制来源网段仅自己的设备。

## 测试

在服务端运行（`http://localhost:8765` 或传 `http://<your-server-host>:8765`）：

```bash
python v3_tracker_test.py          # 离线单元测试：25 项
python v2_selftest.py              # 实时 HTTP 全流程（只 dry-run，不会真点生产窗口）
python v3_clicktest.py             # Tk 测试窗上的真实点击验收（23 项，零偏移）
python v4_wake_test.py             # 实测最小化/遮挡窗口能被唤醒并截到完整画面
```

测试默认把样例输出写到 `evidence/` 和 `logs/`（已在 `.gitignore` 中忽略），不会提交到仓库。

## 隐私与脱敏

本仓库已移除具体部署环境的所有真实 IP、主机名、用户名、绝对路径、Wi-Fi/账号凭据、真实 Agent 会话标题及真实桌面截图；构建/验收证据均未入库。`docs/demo-*.png` 由 `examples/make_demo.py` 用纯假数据合成。使用前请确认自己的 `collectors.py` 采集的是本机数据，且公开 issue/日志时不要粘贴 `logs/` 或 `evidence/` 中的本地信息。

## License

[MIT](LICENSE)

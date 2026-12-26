# Kindle 端脚本（AgentDashboard.sh）

`AgentDashboard.sh` 是给 Kindle KT2（越狱，带 fbink / lipc / eips 的 BusyBox 环境）用的 Scriptlet。界面全部由服务端返回 PNG，Kindle 只做两件事：显示 PNG、上报触摸坐标。

## 依赖（Kindle 端）

- BusyBox `sh`、`dd`、`od` 或 `hexdump`、`tr`、`expr`、`awk`、`cat`
- `curl`（推荐，或 `wget` 作为备用下载器）
- `fbink`（`/mnt/us/libkh/bin/fbink`）、`eips`
- `lipc-get-prop` / `lipc-set-prop`、`stop framework` / `start framework`

## 安装

1. 把 `AgentDashboard.sh` 复制到 Kindle 的 `/mnt/us/`（通过 USB 可见）。
2. 设置服务端地址（必须，脚本不含任何内置地址）：
   - 方式 A：在启动它的 Scriptlet / 启动器里 `export AGENT_DASHBOARD_BASE=http://<your-server-host>:8765` 后再 `sh /mnt/us/AgentDashboard.sh`；
   - 方式 B：直接改脚本顶部 `BASE_URL=${AGENT_DASHBOARD_BASE:-}` 附近的读取逻辑，在启动器环境变量里提供该值。
3. 在 Kindle 书架点击对应 Scriptlet 进入看板。

## 可选环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AGENT_DASHBOARD_BASE` | （必填） | 服务端地址，如 `http://<your-server-host>:8765` |
| `AGENT_DASHBOARD_DATA_DIR` | `/mnt/us` | 日志与数据目录 |
| `AGENT_DASHBOARD_WORK_DIR` | `/tmp` | 临时文件与锁目录 |
| `AGENT_DASHBOARD_FBINK` | `/mnt/us/libkh/bin/fbink` | fbink 路径 |
| `AGENT_DASHBOARD_INPUT_DEVICES` | `/proc/bus/input/devices` | 输入设备表 |
| `AGENT_DASHBOARD_INPUT_DIR` | `/dev/input` | 触摸设备目录 |
| `AGENT_DASHBOARD_SYS_INPUT` | `/sys/class/input` | sysfs 输入信息 |
| `AGENT_DASHBOARD_TOUCH_DEV` | 自动探测 | 强制指定触摸设备（如 `/dev/input/event1`） |
| `AGENT_DASHBOARD_RAW_X_MAX` / `AGENT_DASHBOARD_RAW_Y_MAX` | 自动 | 强制原始坐标最大范围，触摸偏移时用于校准 |

## 行为

- 启动：`GET /view`（附带 Kindle 电量 `batt`、`chg` 参数）→ 用 `fbink` 全屏显示首页。
- 触摸：读取 `input_event`，映射到 0..599 × 0..799 后请求 `GET /tap?x=X&y=Y&batt=..&chg=..`（带 0.8s 防抖）。
- 服务端返回 `X-Action: exit` 时：先把返回的「退出提示」PNG 正常刷出，再停止脚本并 `start framework` 恢复原生界面与屏保。
- 断网兜底：连续请求失败时，点底栏右侧区域（`y>=700` 且 `x>=300`）两次即可本地退出。
- 日志：`/mnt/us/AgentDashboard.log`（超过 64KB 自动轮转）。真机若触摸位置偏移，先看日志里的 `tap raw=... -> (...)` 原始坐标并设置校准变量。

## 排障提示

- **启动即退出并提示 `AGENT_DASHBOARD_BASE is not set`**：没有配置服务端地址。
- **页面空白/一直 Loading**：确认 Kindle 与服务器在同一网络、服务器防火墙允许对应端口、Kindle 能访问 `http://<your-server-host>:8765/health`。
- **点击位置错位**：核对 `AGENT_DASHBOARD_RAW_X_MAX/Y_MAX`；脚本依赖 `od`/`hexdump` 解析 16 字节 `input_event`。
- **无法退出**：首页 `[退出]`，或断网时连点底栏右侧区域；实在不行长按电源键重启 Kindle。

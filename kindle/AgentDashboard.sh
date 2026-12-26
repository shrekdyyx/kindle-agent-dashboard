#!/bin/sh
# =============================================================================
# AgentDashboard.sh  v2.0.3   (Kindle KT2 / FW 5.12.2.2 / WinterBreak jb.sh v2.7.0)
#
# v2.0.3 (v3.1 dashboard):
#   * every /view and /tap request carries the Kindle battery: &batt=<0..100>&chg=<0|1>
#     (gasgauge-info -s -> lipc-get-prop powerd battLevel -> sysfs capacity; charging via
#      lipc-get-prop powerd isCharging -> sysfs status; read failure => params omitted)
#   * when /tap answers X-Action: exit with a valid PNG, that "bye" image is rendered
#     first (fbink/eips), THEN the loop exits and the framework is restarted
#   * also includes v2.0.2: touch device stays open on fd 3 (dd bs=16 count=1 <&3)
#
# v2.0.2 fix (KT2 zforce2 / MT Protocol B losing taps):
#   触摸设备 /dev/input/eventN 只在进入主循环前 `exec 3< "$TOUCH_DEV"` 打开一次并全程
#   常开；read_event_hex 用 `dd bs=16 count=1 <&3` 从 fd 3 读，不再每次循环按路径重开
#   （evdev 每次 open 都是一个新的空队列，读完 1 条就 close 会把同帧剩余事件全丢掉）。
#   前 20 条原始事件（hex + type/code/val）写入日志便于真机校准。
#
# v2.0.1 fix (KT2 Linux 3.0.35 hang after "home /view rendered"):
#   不再用 shell `read` 重定向读任何 /proc 文件（旧 BusyBox 在 seq_file 上会卡死）：
#   now_cs 用 `cat /proc/uptime | awk`，设备表先 `cat /proc/bus/input/devices`
#   到 /tmp/input_devices.txt 再用 awk 解析；并加 step 面包屑日志 + 设备表 N:/H: 行。
#
# 用途：Kindle 书架点击本脚本 → 进入服务端驱动的「AGENT 看板 v2」交互模式。
#   * 启动：GET /view → fbink 全屏显示首页（三张卡片 + [刷新] [退出]）。
#   * 触摸：读取 input_event 的坐标 (ABS_X/ABS_Y 与 ABS_MT_POSITION_X/Y)，
#     映射到 0..599 x 0..799，上报 GET /tap?x=X&y=Y（0.8 秒防抖）。
#     - 响应头 X-Action: exit → 立刻退出主循环，恢复 Kindle 原生界面与屏保；
#     - 否则把响应 PNG 用 fbink -q -c -f -g ... 全屏刷出。
#     UI/交互全部由服务端决定，以后改界面不用再改本脚本。
#   * 退出：
#       1) 首页点右下 [ 退出 ] 按钮（服务端回 X-Action: exit）；
#       2) 兜底：断网/服务端连续失败时，点击底栏右侧区域（y>=700 且 x>=300）
#          连续 2 次即本地退出（防止离线时退不出去）。
#     退出后 trap 必执行 start framework + preventScreenSaver 0。
#
# 运行日志：/mnt/us/AgentDashboard.log（超过 64KB 自动轮转为 .old）
#   每次点击都会记录 raw=(x,y) -> (x,y)，方便实机校准坐标。
#
# 依赖（Kindle 自带 / 已装）：BusyBox sh、dd、od 或 hexdump、tr、expr、
#   curl（或 wget）、fbink（/mnt/us/libkh/bin/fbink）、eips、lipc-set-prop、
#   stop / start framework。不需要 bash / python / jq / evtest。
# =============================================================================

VERSION=2.0.3

# ---- paths / tunables (env overrides exist mainly for the test rig) ---------
DATA_DIR=${AGENT_DASHBOARD_DATA_DIR:-/mnt/us}
WORK_DIR=${AGENT_DASHBOARD_WORK_DIR:-/tmp}
# Required: URL of the dashboard service (set it in the launcher or environment).
BASE_URL=${AGENT_DASHBOARD_BASE:-}
FBINK=${AGENT_DASHBOARD_FBINK:-/mnt/us/libkh/bin/fbink}
INPUT_DEVICES=${AGENT_DASHBOARD_INPUT_DEVICES:-/proc/bus/input/devices}
INPUT_DIR=${AGENT_DASHBOARD_INPUT_DIR:-/dev/input}
SYS_INPUT_DIR=${AGENT_DASHBOARD_SYS_INPUT:-/sys/class/input}
TOUCH_DEV_OVERRIDE=${AGENT_DASHBOARD_TOUCH_DEV:-}
RAW_X_MAX=${AGENT_DASHBOARD_RAW_X_MAX:-}
RAW_Y_MAX=${AGENT_DASHBOARD_RAW_Y_MAX:-}

LOG=$DATA_DIR/AgentDashboard.log
LOCK_DIR=$WORK_DIR/AgentDashboard.lock
PNG_PATH=$WORK_DIR/dashboard.png
TMP_PNG=$WORK_DIR/dashboard.png.new
HDRS=$WORK_DIR/dash_headers.txt
TMP_ERR=$WORK_DIR/dashboard.curl.err
EXIT_FLAG=$WORK_DIR/AgentDashboard.exit
DEV_COPY=$WORK_DIR/input_devices.txt

DEBOUNCE_CS=80           # 0.8 s between two accepted taps
FETCH_TIMEOUT=15         # curl --max-time seconds (tap / view)
CONNECT_TIMEOUT=4        # curl --connect-timeout seconds
WIFI_WAIT_SECS=8         # max seconds to wait for Wi-Fi CONNECTED after wirelessEnable
FETCH_RETRIES=2          # retries of the initial /view after the first failure
OFFLINE_EXIT_AFTER=2     # consecutive failed taps before bottom-right tap exits locally
LOG_MAX_BYTES=65536      # rotate when the log grows beyond this
READ_FAIL_LIMIT=15       # consecutive touch-read failures before giving up

PATH=/mnt/us/libkh/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH
export PATH
if [ -d /mnt/us/libkh/lib ]; then
    LD_LIBRARY_PATH="/mnt/us/libkh/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    export LD_LIBRARY_PATH
fi

# ---- runtime state -----------------------------------------------------------
FRAMEWORK_STOPPED=0
PREVENT_SAVER_SET=0
LOCK_HELD=0
CLEANUP_DONE=0
TOUCH_FD_OPEN=0
LOG_LINES=0
HDR_EVENT_HEXTOOL=none
EV_LOG_COUNT=0
CURL_BIN=""
TOUCH_DEV=""
TOUCH_SOURCE=""
HTTP_RC=0

# touch decoding state
raw_x=0
raw_y=0
touch_down=0
click_pending=0
coords_seen=0
CLICK_READY=0
EXIT_REQUESTED=0
LAST_TAP_CS=0
OFFLINE_STREAK=0

# =============================================================================
# logging (single rotating file, never grows unbounded)
# =============================================================================
log() {
    LOG_LINES=$((LOG_LINES + 1))
    if [ "$LOG_LINES" -ge 20 ]; then
        LOG_LINES=0
        _lsz=$(wc -c < "$LOG" 2>/dev/null)
        _lsz=${_lsz:-0}
        if [ "$_lsz" -gt "$LOG_MAX_BYTES" ]; then
            mv -f "$LOG" "$LOG.old" 2>/dev/null
        fi
    fi
    printf '%s [%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)" "$$" "$*" >> "$LOG" 2>/dev/null
}

# =============================================================================
# time helper: centiseconds since boot.
# NOTE: never use the shell `read` builtin redirected from a /proc file here!
# On the KT2 (Linux 3.0.35 + old BusyBox ash) a byte-at-a-time read on a
# /proc seq_file can hang forever.  `cat` reads big blocks, awk does the math;
# fallback = `date +%s` * 100.
# =============================================================================
now_cs() {
    _cs=$(cat /proc/uptime 2>/dev/null | awk '{ split($1, a, "."); s = a[1] + 0; f = a[2]; if (length(f) < 2) f = f "00"; f = substr(f, 1, 2) + 0; printf "%d\n", s * 100 + f }' 2>/dev/null)
    case "$_cs" in
        ''|*[!0-9]*) _cs=$(( $(date +%s 2>/dev/null || echo 0) * 100 )) ;;
    esac
    printf '%s\n' "$_cs"
}

# =============================================================================
# single instance lock (mkdir is atomic on vfat/ext4)
# =============================================================================
acquire_lock() {
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        echo "$$" > "$LOCK_DIR/pid" 2>/dev/null
        return 0
    fi
    _old=""
    [ -r "$LOCK_DIR/pid" ] && _old=$(cat "$LOCK_DIR/pid" 2>/dev/null)
    if [ -n "$_old" ] && kill -0 "$_old" 2>/dev/null; then
        return 1
    fi
    rm -rf "$LOCK_DIR" 2>/dev/null
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        echo "$$" > "$LOCK_DIR/pid" 2>/dev/null
        return 0
    fi
    return 1
}

# =============================================================================
# watchdog: if the main script dies abnormally (even kill -9 / crash), make
# sure the Kindle UI comes back. Skipped when a newer instance holds the lock.
# It closes stdout/stderr so a scriptlet launcher waiting on EOF is not blocked.
# =============================================================================
start_watchdog() {
    _main=$$
    (
        trap '' HUP INT TERM
        while kill -0 "$_main" 2>/dev/null; do
            sleep 2
        done
        sleep 1
        # a newer instance already running? then do not touch the framework
        if [ -r "$LOCK_DIR/pid" ]; then
            _cur=$(cat "$LOCK_DIR/pid" 2>/dev/null)
            if [ -n "$_cur" ] && [ "$_cur" != "$_main" ] && kill -0 "$_cur" 2>/dev/null; then
                exit 0
            fi
        fi
        lipc-set-prop com.lab126.powerd preventScreenSaver 0 >> "$LOG" 2>&1
        start framework >> "$LOG" 2>&1
        printf '%s [watchdog] main pid %s gone; ensured framework started + preventScreenSaver 0\n' \
            "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)" "$_main" >> "$LOG" 2>/dev/null
    ) < /dev/null > /dev/null 2>&1 &
}

# =============================================================================
# exit / cleanup: always restore the Kindle UI and screensaver
# =============================================================================
on_exit() {
    [ "$CLEANUP_DONE" = "1" ] && return 0
    CLEANUP_DONE=1
    log "cleanup: restoring framework and screensaver"
    if [ "$TOUCH_FD_OPEN" = "1" ]; then
        exec 3<&- 2>/dev/null
        TOUCH_FD_OPEN=0
    fi
    if [ "$FRAMEWORK_STOPPED" = "1" ]; then
        start framework >> "$LOG" 2>&1
        FRAMEWORK_STOPPED=0
        sleep 1
    fi
    if [ "$PREVENT_SAVER_SET" = "1" ]; then
        lipc-set-prop com.lab126.powerd preventScreenSaver 0 >> "$LOG" 2>&1
        PREVENT_SAVER_SET=0
    fi
    rm -f "$TMP_PNG" "$TMP_ERR" "$HDRS" "$EXIT_FLAG" 2>/dev/null
    if [ "$LOCK_HELD" = "1" ]; then
        rm -rf "$LOCK_DIR" 2>/dev/null
        LOCK_HELD=0
    fi
    log "cleanup done; exiting"
}

# =============================================================================
# files / PNG validation
# =============================================================================
file_size() {
    _sz=$(wc -c < "$1" 2>/dev/null)
    echo "${_sz:-0}"
}

# first 8 bytes as 16 lowercase hex chars (PNG signature = 89504e470d0a1a0a)
png_magic() {
    _m=""
    if command -v od >/dev/null 2>&1; then
        _m=$(od -An -tx1 -N 8 "$1" 2>/dev/null | tr -d ' \t\r\n')
    fi
    if [ "$_m" != "89504e470d0a1a0a" ] && command -v hexdump >/dev/null 2>&1; then
        _m=$(hexdump -v -n 8 -e '8/1 "%02x"' "$1" 2>/dev/null | tr -d ' \t\r\n')
    fi
    printf '%s\n' "$_m"
}

png_ok() {
    [ -s "$1" ] || return 1
    _fsz=$(file_size "$1")
    [ "$_fsz" -ge 1000 ] || return 1
    [ "$(png_magic "$1")" = "89504e470d0a1a0a" ] || return 1
    return 0
}

# choose a working "bytes -> hex" tool for 16-byte input_event records
detect_hex_tool() {
    HDR_EVENT_HEXTOOL=none
    if command -v hexdump >/dev/null 2>&1; then
        _t=$(printf '\001\000\002\000\003\000\004\000' | hexdump -v -n 8 -e '8/1 "%02x"' 2>/dev/null | tr -d ' \t\r\n')
        if [ "$_t" = "0100020003000400" ]; then
            HDR_EVENT_HEXTOOL=hexdump
            return 0
        fi
    fi
    if command -v od >/dev/null 2>&1; then
        _t=$(printf '\001\000\002\000\003\000\004\000' | od -An -tx1 -N 8 2>/dev/null | tr -d ' \t\r\n')
        if [ "$_t" = "0100020003000400" ]; then
            HDR_EVENT_HEXTOOL=od
            return 0
        fi
    fi
    return 1
}

# =============================================================================
# touchscreen discovery (pure sh, no awk/grep needed)
#   /proc/bus/input/devices blocks:
#     N: Name="zforce Touchscreen"
#     H: Handlers=event1
#   match name against zforce|touch|cyttsp|elan|ft5x|max11801, take its eventX
# =============================================================================
extract_event_node() {
    for _w in $1; do
        case "$_w" in
            *=event[0-9]*)
                _ev=${_w#*=event}
                _ev=${_ev%%[!0-9]*}
                printf 'event%s\n' "$_ev"
                return 0
                ;;
            event[0-9]*)
                _ev=${_w#event}
                _ev=${_ev%%[!0-9]*}
                printf 'event%s\n' "$_ev"
                return 0
                ;;
        esac
    done
    return 1
}

name_is_touch() {
    _lc=$(printf '%s' "$1" | tr 'A-Z' 'a-z')
    case "$_lc" in
        *zforce*|*touch*|*cyttsp*|*elan*|*ft5x*|*max11801*) return 0 ;;
    esac
    return 1
}

detect_touch_device() {
    TOUCH_DEV=""
    TOUCH_SOURCE=""
    # 0) explicit override (test rig / manual)
    if [ -n "$TOUCH_DEV_OVERRIDE" ] && [ -r "$TOUCH_DEV_OVERRIDE" ]; then
        TOUCH_DEV="$TOUCH_DEV_OVERRIDE"
        TOUCH_SOURCE="override env"
        return 0
    fi
    # 1) copy /proc/bus/input/devices to a regular file first (cat reads in big
    #    blocks; a shell read loop redirected from /proc can spin on seq_file),
    #    then parse that plain file with awk (fallback: plain sh loop).
    if [ -r "$INPUT_DEVICES" ]; then
        if cat "$INPUT_DEVICES" > "$DEV_COPY" 2>/dev/null && [ -s "$DEV_COPY" ]; then
            _dsz=$(file_size "$DEV_COPY")
            log "step: input_devices copied to $DEV_COPY (${_dsz} bytes)"
            _dump=$(grep -E '^(N:|H:)' "$DEV_COPY" 2>/dev/null | head -n 60 | tr '\n' '|' | cut -c1-1500)
            log "devices(N/H): $_dump"
            _cands=""
            if command -v awk >/dev/null 2>&1; then
                _cands=$(awk '
                    function check(n, h,   lc) {
                        lc = tolower(n)
                        if (lc ~ /zforce|touch|cyttsp|elan|ft5x|max11801/ && match(h, /event[0-9]+/)) {
                            print substr(h, RSTART, RLENGTH); found = 1
                        }
                    }
                    /^N:/ { name = $0 }
                    /^H:/ { hand = $0 }
                    /^[[:space:]]*$/ { if (hand != "") { check(name, hand); name = ""; hand = "" } }
                    END { if (!found && hand != "") { check(name, hand) } }
                ' "$DEV_COPY" 2>/dev/null)
            fi
            if [ -n "$_cands" ]; then
                for _ev in $_cands; do
                    if [ -r "$INPUT_DIR/$_ev" ]; then
                        TOUCH_DEV="$INPUT_DIR/$_ev"
                        TOUCH_SOURCE="proc: $_ev matched by name (zforce|touch|cyttsp|elan|ft5x|max11801)"
                        return 0
                    fi
                done
                log "matched event node(s) [$(printf '%s' "$_cands" | tr '\n' ' ')] not readable under $INPUT_DIR"
            fi
            # awk missing/failed: scan the regular temp file (never /proc) in sh
            _name=""
            _handlers=""
            while IFS= read -r _line || [ -n "$_line" ]; do
                case "$_line" in
                    N:*) _name="$_line" ;;
                    H:*) _handlers="$_line" ;;
                    "")
                        if [ -n "$_handlers" ] && name_is_touch "$_name"; then
                            _ev=$(extract_event_node "$_handlers")
                            if [ -n "$_ev" ] && [ -r "$INPUT_DIR/$_ev" ]; then
                                TOUCH_DEV="$INPUT_DIR/$_ev"
                                TOUCH_SOURCE="proc(sh): $_name [$_handlers]"
                                return 0
                            fi
                        fi
                        _name=""
                        _handlers=""
                        ;;
                esac
            done < "$DEV_COPY"
            if [ -n "$_handlers" ] && name_is_touch "$_name"; then
                _ev=$(extract_event_node "$_handlers")
                if [ -n "$_ev" ] && [ -r "$INPUT_DIR/$_ev" ]; then
                    TOUCH_DEV="$INPUT_DIR/$_ev"
                    TOUCH_SOURCE="proc(sh,eof): $_name [$_handlers]"
                    return 0
                fi
            fi
        else
            log "WARN: cannot copy $INPUT_DEVICES to $DEV_COPY"
        fi
    else
        log "WARN: $INPUT_DEVICES not readable"
    fi
    # 2) fallbacks: event1, event2, event0, then any readable event*
    for _cand in event1 event2 event0; do
        if [ -r "$INPUT_DIR/$_cand" ]; then
            TOUCH_DEV="$INPUT_DIR/$_cand"
            TOUCH_SOURCE="fallback $INPUT_DIR/$_cand"
            return 0
        fi
    done
    for _cand in "$INPUT_DIR"/event*; do
        if [ -r "$_cand" ]; then
            TOUCH_DEV="$_cand"
            TOUCH_SOURCE="fallback(any) $_cand"
            return 0
        fi
    done
    TOUCH_SOURCE="none"
    return 1
}

# read one 16-byte input_event from the ALREADY OPEN touch fd 3 -> EV_HEX.
# The device is opened exactly once (`exec 3< "$TOUCH_DEV"` before the main
# loop) and never reopened per event: every open() of an evdev node creates a
# fresh, empty client queue, so opening/closing per read throws away the rest
# of the touch frame (POS_X/POS_Y/SYN) and no tap could ever complete.
read_event_hex() {
    EV_HEX=""
    if [ "$HDR_EVENT_HEXTOOL" = "hexdump" ]; then
        EV_HEX=$(dd bs=16 count=1 <&3 2>/dev/null | hexdump -v -n 16 -e '16/1 "%02x"' 2>/dev/null | tr -d ' \t\r\n')
    elif [ "$HDR_EVENT_HEXTOOL" = "od" ]; then
        EV_HEX=$(dd bs=16 count=1 <&3 2>/dev/null | od -An -tx1 -N 16 2>/dev/null | tr -d ' \t\r\n')
    else
        return 1
    fi
    [ "${#EV_HEX}" -eq 32 ] || return 1
    return 0
}

# little-endian 32-bit value at the end of a record -> decimal (for coordinates)
hex_le32_to_dec() {
    _h="$1"
    _b0=${_h%??????}
    _t=${_h#??}
    _b1=${_t%????}
    _t=${_t#??}
    _b2=${_t%??}
    _b3=${_t#??}
    echo $(( 0x$_b3$_b2$_b1$_b0 ))
}

# 32-bit ARM little-endian input_event layout (16 bytes):
#   [0..7]   timeval (tv_sec, tv_usec)
#   [8..9]   type   (u16 LE)   -> hex chars 16..19
#   [10..11] code   (u16 LE)   -> hex chars 20..23
#   [12..15] value  (s32 LE)   -> hex chars 24..31
# Coordinates:
#   EV_ABS(0300) ABS_X(0000) / ABS_Y(0100)                    single-touch
#   EV_ABS(0300) ABS_MT_POSITION_X(3500) / _Y(3600)           multi-touch
#   EV_ABS(0300) ABS_MT_TRACKING_ID(3900): -1 (ffffffff) = finger up
#   EV_KEY(0100) BTN_TOUCH(4a01): value 0 = finger up
# A tap is committed on EV_SYN(0000)/SYN_REPORT(0000) while click_pending=1
# (click_pending is armed by a finger-up edge), so one physical touch = one tap.
process_event() {
    CLICK_READY=0
    _hex="$1"
    [ "${#_hex}" -eq 32 ] || return 0
    _rest=${_hex#????????????????}
    _type=${_rest%????????????}
    _t2=${_rest#????}
    _code=${_t2%????????}
    _val=${_t2#????}
    case "$_type" in
        0300)   # EV_ABS
            case "$_code" in
                0000|3500)  # ABS_X / ABS_MT_POSITION_X
                    raw_x=$(hex_le32_to_dec "$_val")
                    coords_seen=1
                    ;;
                0100|3600)  # ABS_Y / ABS_MT_POSITION_Y
                    raw_y=$(hex_le32_to_dec "$_val")
                    coords_seen=1
                    ;;
                3900)       # ABS_MT_TRACKING_ID
                    if [ "$_val" = "ffffffff" ]; then
                        if [ "$touch_down" = "1" ]; then click_pending=1; fi
                        touch_down=0
                    else
                        if [ "$touch_down" = "0" ]; then touch_down=1; click_pending=0; fi
                    fi
                    ;;
            esac
            ;;
        0100)   # EV_KEY
            if [ "$_code" = "4a01" ]; then   # BTN_TOUCH
                if [ "$_val" = "00000000" ]; then
                    if [ "$touch_down" = "1" ]; then click_pending=1; fi
                    touch_down=0
                else
                    if [ "$touch_down" = "0" ]; then touch_down=1; click_pending=0; fi
                fi
            fi
            ;;
        0000)   # EV_SYN
            if [ "$_code" = "0000" ] && [ "$click_pending" = "1" ]; then
                click_pending=0
                if [ "$coords_seen" = "1" ]; then
                    CLICK_READY=1
                fi
            fi
            ;;
    esac
}

# raw -> panel coordinates.
#   0..native_max (600 / 800) is taken as-is (KT2 zForce native range);
#   anything bigger is scaled: explicit RAW_*_MAX override if given, else 12-bit (4096).
map_axis() {
    _r="$1"
    _n="$2"
    _o="$3"
    case "$_r" in ''|*[!0-9]*) echo 0; return 0 ;; esac
    if [ -n "$_o" ]; then
        case "$_o" in *[!0-9]*) _o="" ;; esac
    fi
    if [ -n "$_o" ] && [ "$_o" -gt 0 ]; then
        echo $(( _r * _n / _o ))
        return 0
    fi
    if [ "$_r" -le "$_n" ]; then
        echo "$_r"
    else
        echo $(( _r * _n / 4096 ))
    fi
}

# =============================================================================
# networking: GET url -> body file + header file; sets HTTP_RC
# =============================================================================
http_get() {
    _url="$1"
    _out="$2"
    _hdr="$3"
    rm -f "$_out" "$_hdr" 2>/dev/null
    if [ -n "$CURL_BIN" ]; then
        "$CURL_BIN" -fsS --connect-timeout "$CONNECT_TIMEOUT" --max-time "$FETCH_TIMEOUT" -D "$_hdr" -o "$_out" "$_url" 2> "$TMP_ERR"
        HTTP_RC=$?
    else
        # wget fallback: -S prints response headers to stderr
        wget -S -T "$FETCH_TIMEOUT" -O "$_out" "$_url" > "$TMP_ERR" 2>&1
        HTTP_RC=$?
        if [ -s "$TMP_ERR" ]; then
            grep -i -E 'HTTP/|X-Action:|X-Page:|X-Agent:|X-Mode:|X-Capture:' "$TMP_ERR" > "$_hdr" 2>/dev/null || cp "$TMP_ERR" "$_hdr" 2>/dev/null
        fi
    fi
    [ "$HTTP_RC" -eq 0 ]
}

header_has_exit() {
    [ -f "$1" ] || return 1
    tr -d '\r' < "$1" 2>/dev/null | grep -i -E '^[[:space:]]*x-action:[[:space:]]*exit' >/dev/null 2>&1
}

http_error_detail() {
    _d=$(tail -n 1 "$TMP_ERR" 2>/dev/null | tr -d '\r' | cut -c1-70)
    printf '%s' "$_d"
}

# =============================================================================
# battery (v2.0.3): read Kindle battery % + charging flag with commands only
# (never a shell `read` redirected from /sys or /proc). Any failure -> empty
# BATT_PCT => the batt/chg query params are silently omitted; never blocks.
# =============================================================================
read_battery() {
    BATT_PCT=""
    BATT_CHG=""
    _bv=""
    # 1) gasgauge-info -s   ("60%" -> 60)
    if command -v gasgauge-info >/dev/null 2>&1; then
        _bv=$(gasgauge-info -s 2>/dev/null | tr -cd '0-9' | head -c 3)
    fi
    # 2) lipc-get-prop com.lab126.powerd battLevel
    if [ -z "$_bv" ]; then
        _bv=$(lipc-get-prop com.lab126.powerd battLevel 2>/dev/null | tr -cd '0-9' | head -c 3)
    fi
    # 3) sysfs: cat /sys/class/power_supply/*/capacity | head -n 1
    if [ -z "$_bv" ]; then
        _bv=$(cat /sys/class/power_supply/*/capacity 2>/dev/null | head -n 1 | tr -cd '0-9' | head -c 3)
    fi
    case "$_bv" in
        ''|*[!0-9]*) _bv="" ;;
        *)
            _bv=$(printf '%s' "$_bv" | sed 's/^0*//')
            [ -z "$_bv" ] && _bv=0
            if [ "$_bv" -ge 0 ] && [ "$_bv" -le 100 ]; then
                BATT_PCT=$_bv
            fi
            ;;
    esac
    # charging: lipc-get-prop com.lab126.powerd isCharging (1/true -> 1)
    _bc=$(lipc-get-prop com.lab126.powerd isCharging 2>/dev/null | tr -d '\r\n ')
    case "$_bc" in
        1|true|TRUE|True|yes|on) BATT_CHG=1 ;;
        0|false|FALSE|False|no|off) BATT_CHG=0 ;;
    esac
    # fallback: sysfs status contains "Charging"
    if [ -z "$BATT_CHG" ]; then
        _bs=$(cat /sys/class/power_supply/*/status 2>/dev/null | head -n 1)
        case "$_bs" in
            *Charging*|*charging*) BATT_CHG=1 ;;
        esac
    fi
    # battery known but charging unknown -> report chg=0
    if [ -n "$BATT_PCT" ] && [ -z "$BATT_CHG" ]; then
        BATT_CHG=0
    fi
    if [ -z "$BATT_PCT" ]; then
        BATT_CHG=""
    fi
    return 0
}

# prints "<sep>batt=<pct>&chg=<0|1>" when a reading is available, else nothing
#   sep = "?" for /view (first query param), "&" for /tap (x & y already present)
battery_query() {
    _sep="${1:-&}"
    read_battery
    if [ -n "$BATT_PCT" ]; then
        printf '%s' "$_sep"
        printf 'batt=%s&chg=%s' "$BATT_PCT" "${BATT_CHG:-0}"
    fi
}

wait_for_wifi() {
    lipc-set-prop com.lab126.cmd wirelessEnable 1 >> "$LOG" 2>&1
    _n=0
    while [ "$_n" -lt "$WIFI_WAIT_SECS" ]; do
        _st=$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null | tr -d '\r')
        if [ "$_st" = "CONNECTED" ]; then
            log "wifi CONNECTED after ${_n}s"
            return 0
        fi
        sleep 1
        _n=$((_n + 1))
    done
    log "wifi not CONNECTED after ${WIFI_WAIT_SECS}s (cmState=$_st)"
    return 1
}

# =============================================================================
# rendering: fbink first, eips fallback
# =============================================================================
render_png() {
    _png="$1"
    if [ -x "$FBINK" ]; then
        "$FBINK" -q -c -f -g "file=$_png,w=600,h=800" >> "$LOG" 2>&1
        _rc=$?
        if [ "$_rc" -eq 0 ]; then
            log "rendered with fbink"
            return 0
        fi
        log "fbink failed rc=$_rc; falling back to eips"
    else
        log "fbink not executable at $FBINK; falling back to eips"
    fi
    if command -v eips >/dev/null 2>&1; then
        eips -c >> "$LOG" 2>&1
        eips -g "$_png" >> "$LOG" 2>&1
        _rc=$?
        if [ "$_rc" -eq 0 ]; then
            log "rendered with eips"
            return 0
        fi
        log "eips failed rc=$_rc"
    else
        log "eips not found"
    fi
    return 1
}

# on-screen text: FBInk built-in bitmap font is Latin-only, so keep it ASCII
show_message() {
    _msg="$1"
    log "screen message: $(printf '%s' "$_msg" | tr '\n' '|')"
    if [ -x "$FBINK" ]; then
        "$FBINK" -q -c -f -m -M -p -S 2 "$_msg" >> "$LOG" 2>&1 && return 0
        "$FBINK" -q -c -f -m "$_msg" >> "$LOG" 2>&1 && return 0
    fi
    if command -v eips >/dev/null 2>&1; then
        eips -c >> "$LOG" 2>&1
        eips "$_msg" >> "$LOG" 2>&1
        return 0
    fi
    return 1
}

show_offline_screen() {
    _r=$(printf '%s' "$1" | tr -cd 'A-Za-z0-9 ._=:-' | cut -c1-42)
    _m="AGENT DASHBOARD OFFLINE
$_r
Tap screen to retry
Tap bottom-right: exit"
    log "show offline screen: $_r"
    show_message "$_m"
}

# =============================================================================
# pages
# =============================================================================
load_home_view() {
    _attempt=1
    _reason="unknown"
    _bq=$(battery_query '?')
    log "GET /view$_bq"
    while [ "$_attempt" -le $((FETCH_RETRIES + 1)) ]; do
        if http_get "$BASE_URL/view$_bq" "$TMP_PNG" "$HDRS"; then
            if png_ok "$TMP_PNG"; then
                if render_png "$TMP_PNG"; then
                    mv -f "$TMP_PNG" "$PNG_PATH" 2>/dev/null
                    log "home /view rendered (attempt $_attempt, $(file_size "$PNG_PATH") bytes)"
                    return 0
                fi
                _reason="render failed (fbink/eips)"
                log "render failed on /view (attempt $_attempt)"
            else
                _reason="server sent invalid image"
                log "invalid PNG from /view (attempt $_attempt)"
            fi
        else
            _reason="cannot reach server rc=$HTTP_RC $(http_error_detail)"
            log "GET /view failed (attempt $_attempt): rc=$HTTP_RC $(http_error_detail)"
        fi
        if [ "$_attempt" -le "$FETCH_RETRIES" ]; then
            log "retry $_attempt/$FETCH_RETRIES: enabling wifi and waiting"
            wait_for_wifi
        fi
        _attempt=$((_attempt + 1))
    done
    log "initial /view FAILED: $_reason"
    show_offline_screen "$_reason"
    return 1
}

# one tap -> GET /tap?x=&y= -> X-Action: exit ? leave : render returned PNG
handle_tap() {
    _x="$1"
    _y="$2"
    _bq=$(battery_query '&')
    _url="$BASE_URL/tap?x=$_x&y=$_y$_bq"
    log "tap -> GET $_url"
    if http_get "$_url" "$TMP_PNG" "$HDRS"; then
        if header_has_exit "$HDRS"; then
            # v2.0.3: show the server's "bye" frame first, then leave so the user
            # sees "正在退出看板 / 恢复 Kindle 书架中…" while the framework restarts
            if png_ok "$TMP_PNG"; then
                if render_png "$TMP_PNG"; then
                    mv -f "$TMP_PNG" "$PNG_PATH" 2>/dev/null
                    log "exit notice rendered ($(file_size "$PNG_PATH") bytes)"
                else
                    log "exit notice render failed (continuing exit)"
                fi
            else
                log "X-Action: exit without a valid bye PNG (continuing exit)"
            fi
            log "server answered X-Action: exit -> leaving dashboard"
            EXIT_REQUESTED=1
            return 0
        fi
        if png_ok "$TMP_PNG"; then
            if render_png "$TMP_PNG"; then
                mv -f "$TMP_PNG" "$PNG_PATH" 2>/dev/null
                OFFLINE_STREAK=0
                log "tap rendered ok ($(file_size "$PNG_PATH") bytes)"
                return 0
            fi
            _reason="render failed (fbink/eips)"
            log "render failed for tap $_x,$_y"
        else
            _reason="server sent invalid image"
            log "invalid PNG for tap $_x,$_y"
        fi
    else
        _reason="cannot reach server rc=$HTTP_RC $(http_error_detail)"
        log "tap request failed: rc=$HTTP_RC $(http_error_detail)"
    fi

    OFFLINE_STREAK=$((OFFLINE_STREAK + 1))
    # offline fallback exit: bottom-right area (y >= 700 and x >= 300)
    if [ "$_y" -ge 700 ] && [ "$_x" -ge 300 ] && [ "$OFFLINE_STREAK" -ge "$OFFLINE_EXIT_AFTER" ]; then
        log "offline fallback exit: bottom-right tapped with $OFFLINE_STREAK consecutive failures -> leaving"
        EXIT_REQUESTED=1
        return 0
    fi
    show_offline_screen "$_reason"
    return 1
}

# =============================================================================
# main
# =============================================================================
main() {
    [ -d "$DATA_DIR" ] || mkdir -p "$DATA_DIR" 2>/dev/null
    [ -d "$WORK_DIR" ] || mkdir -p "$WORK_DIR" 2>/dev/null
    log "==== AgentDashboard.sh v$VERSION starting (pid $$) ===="
    log "base=$BASE_URL fbink=$FBINK work_dir=$WORK_DIR raw_x_max=${RAW_X_MAX:-auto} raw_y_max=${RAW_Y_MAX:-auto}"

    if [ -z "$BASE_URL" ]; then
        log "ERROR: AGENT_DASHBOARD_BASE is not set (e.g. AGENT_DASHBOARD_BASE=http://your-host:8765)"
        echo "AGENT_DASHBOARD_BASE is not set" >&2
        exit 1
    fi

    if ! acquire_lock; then
        log "another AgentDashboard instance is already running; exiting"
        exit 0
    fi
    LOCK_HELD=1
    trap on_exit EXIT
    trap 'log "signal caught (INT/TERM/HUP); exiting"; exit 0' INT TERM HUP
    start_watchdog

    rm -f "$EXIT_FLAG" 2>/dev/null

    CURL_BIN=$(command -v curl 2>/dev/null)
    if [ -n "$CURL_BIN" ]; then
        log "downloader: $CURL_BIN"
    elif command -v wget >/dev/null 2>&1; then
        log "curl not found; downloader: wget fallback"
    else
        log "WARN: neither curl nor wget found; requests will fail"
    fi
    if detect_hex_tool; then
        log "event hex tool: $HDR_EVENT_HEXTOOL"
    else
        log "ERROR: neither od nor hexdump can dump bytes; cannot read touch input"
        show_message "AGENT DASHBOARD ERROR
od/hexdump unavailable
cannot read touch input"
        sleep 3
        exit 1
    fi

    # ---- enter full-screen dashboard mode ----------------------------------
    log "preventScreenSaver=1 and stopping framework"
    lipc-set-prop com.lab126.powerd preventScreenSaver 1 >> "$LOG" 2>&1
    PREVENT_SAVER_SET=1
    stop framework >> "$LOG" 2>&1
    FRAMEWORK_STOPPED=1
    sleep 1

    show_message "AGENT DASHBOARD
Loading..."

    log "step: load_home_view (GET $BASE_URL/view)"
    load_home_view

    log "step: now_cs after /view"
    LAST_TAP_CS=$(now_cs)
    log "step: now_cs done (LAST_TAP_CS=$LAST_TAP_CS)"

    # ---- find the touchscreen ----------------------------------------------
    log "step: detect_touch_device (input=$INPUT_DEVICES dir=$INPUT_DIR)"
    if ! detect_touch_device; then
        log "ERROR: no readable touchscreen event device (looked in $INPUT_DEVICES and $INPUT_DIR)"
        show_message "AGENT DASHBOARD ERROR
No touchscreen device found
Check /mnt/us/AgentDashboard.log"
        sleep 5
        exit 1
    fi
    log "touch device: $TOUCH_DEV (source: $TOUCH_SOURCE)"
    _evn=${TOUCH_DEV##*/}
    if [ -r "$SYS_INPUT_DIR/$_evn/device/capabilities/abs" ]; then
        log "abs capabilities ($_evn): $(cat "$SYS_INPUT_DIR/$_evn/device/capabilities/abs" 2>/dev/null)"
    fi

    # ---- open the touchscreen ONCE on fd 3 (kept open for the whole session) --
    log "step: opening touch device on fd 3: $TOUCH_DEV"
    if [ ! -r "$TOUCH_DEV" ]; then
        log "ERROR: touch device $TOUCH_DEV is not readable"
        show_message "AGENT DASHBOARD ERROR
Touch device not readable
Check /mnt/us/AgentDashboard.log"
        sleep 5
        exit 1
    fi
    exec 3< "$TOUCH_DEV"
    TOUCH_FD_OPEN=1
    log "step: touch device open on fd 3 (no per-event reopen); first 20 raw events will be logged"

    # ---- touch loop ----------------------------------------------------------
    read_fail=0
    log "step: entering touch loop (coordinates passed through to $BASE_URL/tap, debounce 0.8s)"

    while :; do
        if [ -e "$EXIT_FLAG" ]; then
            log "exit flag $EXIT_FLAG found; exiting"
            break
        fi
        if ! read_event_hex; then
            read_fail=$((read_fail + 1))
            if [ "$read_fail" -ge "$READ_FAIL_LIMIT" ]; then
                log "ERROR: $read_fail consecutive read failures on $TOUCH_DEV; exiting"
                show_message "AGENT DASHBOARD ERROR
Touch device read failed
Check /mnt/us/AgentDashboard.log"
                sleep 3
                break
            fi
            sleep 1
            continue
        fi
        read_fail=0
        # first 20 raw events -> log (hex + little-endian type/code/value) for on-device calibration
        if [ "$EV_LOG_COUNT" -lt 20 ]; then
            EV_LOG_COUNT=$((EV_LOG_COUNT + 1))
            _er=${EV_HEX#????????????????}
            _ety=${_er%????????????}
            _ecd=${_er#????}
            _ecd=${_ecd%????????}
            _evl=${_er#????????}
            log "ev#${EV_LOG_COUNT} raw=$EV_HEX type=$_ety code=$_ecd val=$_evl"
        fi
        process_event "$EV_HEX"
        if [ "$CLICK_READY" = "1" ]; then
            CLICK_READY=0
            _rx=$raw_x
            _ry=$raw_y
            _now=$(now_cs)
            # log every completed touch (raw + mapped) for on-device calibration
            _mx=$(map_axis "$_rx" 600 "$RAW_X_MAX")
            _my=$(map_axis "$_ry" 800 "$RAW_Y_MAX")
            [ "$_mx" -lt 0 ] && _mx=0
            [ "$_mx" -gt 599 ] && _mx=599
            [ "$_my" -lt 0 ] && _my=0
            [ "$_my" -gt 799 ] && _my=799
            if [ "$LAST_TAP_CS" -ne 0 ]; then
                _gap=$((_now - LAST_TAP_CS))
                if [ "$_gap" -lt "$DEBOUNCE_CS" ]; then
                    log "tap debounced (gap=${_gap}cs < ${DEBOUNCE_CS}cs) raw=($_rx,$_ry) -> ($_mx,$_my)"
                    continue
                fi
            fi
            LAST_TAP_CS=$_now
            log "tap raw=($_rx,$_ry) -> ($_mx,$_my)"
            handle_tap "$_mx" "$_my"
            if [ "$EXIT_REQUESTED" = "1" ]; then
                log "leaving main loop (server exit or offline fallback)"
                break
            fi
        fi
    done
    # exit -> EXIT trap restores framework/screensaver
}

main "$@"

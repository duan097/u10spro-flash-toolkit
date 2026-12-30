# -*- coding: utf-8 -*-
"""
中兴微超级工具箱 —— 多平台随身 WiFi / 便携路由维护平台 · 融合后端
融合来源：
  1. ZTEWIFI\\工具箱.bat（12 项 ADB 功能，指令逐条原样移植）
  2. cpetools-exploration（ufiTool 系列 Lua 工具，动态枚举 .cmd 启动器）
  3. 企鹅WIFI助手（C:\\punguin_tool\\home.exe）
仅用 Python 标准库，无需安装任何依赖。
"""
import json
import os
import sys
import hashlib
import shutil
import socket
import smtplib
import subprocess
import threading
import time
import zipfile
import tempfile
import urllib.request
import urllib.parse
import http.cookiejar
import webbrowser
from email.mime.text import MIMEText
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 后台调用子进程一律隐藏控制台窗口，避免 pythonw 常驻时反复闪黑窗
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

# 便携 runtime（embeddable）不自动加 cwd，显式保证本目录可导入
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import flashkit
import dlrescue
import serialkit
import tray

SHUTDOWN = threading.Event()
SHUTDOWN_CB = None
SER = serialkit.SerialPort(lambda msg, kind="info": JOB.log(msg, kind))

# ---------------- 路径配置（便携候选链：工具箱内置 deps/ → 便携包同层 → 原始位置） ----------------
BASE     = os.path.dirname(os.path.abspath(__file__))
UI_DIR   = os.path.join(BASE, "ui")
BACKUP   = os.path.join(BASE, "backup")
DEPS     = os.path.join(BASE, "deps")
PARENT   = os.path.dirname(BASE)   # 便携包同层：deps 目录可与工具箱平级摆放

def _first_dir(*cands):
    for c in cands:
        if c and os.path.isdir(c):
            return c
    return ""

def _first_file(*cands):
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""

ZTE = _first_dir(
    os.path.join(DEPS, "ZTEWIFI"),
    os.path.join(PARENT, "中兴微设备通用一键工具箱", "ZTEWIFI"),
    r"C:\Users\07\Desktop\中兴微设备通用一键工具箱\ZTEWIFI",
)
CPE = _first_dir(
    os.path.join(DEPS, "cpetools-exploration"),  # 便携坑位：原版 ufiTool 启动器 + 企鹅工具启动器
    os.path.join(DEPS, "ZTEWIFI"),               # 兜底：ufiTool lua54.exe 放 deps/ZTEWIFI/bin/
    os.path.join(PARENT, "中兴微设备通用一键工具箱", "cpetools-exploration"),
    r"C:\Users\07\Desktop\中兴微设备通用一键工具箱\cpetools-exploration",
)
CPE_BIN = os.path.join(CPE, "bin") if CPE else ""
PENGUIN = _first_dir(
    os.path.join(DEPS, "punguin_tool"),
    r"C:\punguin_tool",
)
SWA      = os.path.join(DEPS, "随身wifi助手")
TOOLS    = os.path.join(BASE, "tools")
UNLOCK_DIR = os.path.join(TOOLS, "zte_sim_unlock")          # SIM 解锁密码计算器
MF936    = os.path.join(DEPS, "MF936刷机工具")               # MF936 F32Pro 一键刷入/恢复
U10SPRO  = os.path.join(TOOLS, "u10spro_flasher")            # U10S Pro 无编程器刷机工具

ADB = _first_file(
    os.path.join(SWA, "adb.exe"),          # 随身WiFi助手自带 adb（目录内，随包便携）
    os.path.join(DEPS, "adb", "adb.exe"),
    os.path.join(ZTE, "adb.exe") if ZTE else "",
    os.path.join(PENGUIN, "adb.exe") if PENGUIN else "",
) or os.path.join(SWA, "adb.exe")          # 兜底占位：资源自检会明确报告缺失
FASTBOOT = os.path.join(SWA, "fastboot.exe")
PORT     = 8199   # 便携版专用端口（8399 留给 D 盘主工具箱，两套可并存）
REAL_PORT = PORT  # 实际绑定端口（占用回落 +1~+9），/api/version 暴露给界面显示
APP_VER  = "U10SPro-1.0"           # 便携版独立版本号，升级通道比对基准

CREATE_NEW_CONSOLE = 0x00000010

# ---------------- 输入校验（这些值会拼进设备端 shell 命令，必须白名单化） ----------------
import re as _re
_IP_RE   = _re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
_URL_RE  = _re.compile(r"^https?://[\w\-.:/%%?&=]+$")

def _check_ip(ip, default=""):
    ip = (ip or default).strip()
    if not _IP_RE.match(ip):
        raise RuntimeError("IP 格式无效：%r（应为如 192.168.0.1）" % ip)
    return ip

def _check_url(url):
    url = (url or "").strip()
    if not _URL_RE.match(url):
        raise RuntimeError("URL 格式无效（仅 http/https，且不得包含引号/空格）")
    return url

# ---------------- 日志引擎（单任务串行） ----------------
class Job:
    def __init__(self):
        self.lines = []
        self.running = False
        self.name = ""
        self.hint = None    # 小白提示条 {"kind":"act/ok/err","msg":"..."}；None=隐藏
        self.lock = threading.Lock()

    def log(self, msg, kind="info"):
        with self.lock:
            self.lines.append({"t": time.strftime("%H:%M:%S"), "kind": kind, "msg": str(msg)})

    def say(self, kind, msg):
        """页面横幅：用大白话告诉用户现在该做什么 / 结果如何"""
        with self.lock:
            self.hint = {"kind": kind, "msg": str(msg)}

    def snapshot(self):
        with self.lock:
            return {"running": self.running, "name": self.name,
                    "hint": self.hint, "lines": self.lines[-600:]}

    def start(self, name, fn):
        if self.running:
            return False
        def runner():
            self.running = True
            self.name = name
            self.lines = []
            self.hint = None
            self.log("▶ 开始任务：%s" % name, "title")
            try:
                fn()
                self.log("✔ 任务完成：%s" % name, "ok")
            except Exception as e:
                self.log("✘ 任务异常：%s" % e, "err")
                self.say("err", "任务失败（上方红字是原因）。多数情况直接点「开始」重跑即可：备份自动续传，不会从头来。")
            finally:
                self.running = False
        threading.Thread(target=runner, daemon=True).start()
        return True

JOB = Job()

# ---------------- adb 基础封装 ----------------
def _adb(args, timeout=120):
    p = subprocess.run([ADB] + args, capture_output=True, timeout=timeout,
                       text=True, errors="replace", creationflags=NO_WINDOW)
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode, out.strip()

# ---------------- 设备档案（低频采集，8 秒缓存，不拖慢每秒状态轮询） ----------------
_DEV_INFO_CACHE = {"t": 0.0, "data": {}}
_DEV_INFO_LOCK = threading.Lock()

def _probe(cmd, timeout=6):
    """静默 adb shell 采集，失败返回空串，不写日志（避免刷屏）；
    设备侧偶发超时（2026-12-27 实测），空结果静默重试一次"""
    for _ in range(2):
        try:
            rc, out = _adb(["shell", cmd], timeout=timeout)
            if rc == 0:
                out = (out or "").strip()
                if out:
                    return out
        except Exception:
            pass
        time.sleep(0.4)
    return ""

_WEB_SESS = {"s": None, "ip": "", "ok_t": 0.0, "retry_t": 0.0}

def _web_session(ip, ttl=1800):
    """复用 Web 后台登录态（30 分钟）；登录被锁/刚失败时按解锁倒计时推迟重试。
    坑（2026-12-27 实测）：该固件对连续 LOGIN 计数，偶发失败 3 次即锁 300 秒——
    所以绝不能频繁重登，更不能在锁定期内硬撞。"""
    now = time.time()
    if _WEB_SESS["s"] is not None and _WEB_SESS["ip"] == ip and now - _WEB_SESS["ok_t"] < ttl:
        return _WEB_SESS["s"]
    if now < _WEB_SESS["retry_t"]:      # 锁定/失败冷却期内，静默返回
        return None
    s = ZteWebSession(ip)
    ok, msg = s.login("admin")
    if ok:
        time.sleep(1.0)     # 实测：登录后立即查询个别字段（hardware_version 等）会返回空，等 1 秒再采
        _WEB_SESS.update(s=s, ip=ip, ok_t=now)
        _WEB_SESS["retry_t"] = 0.0
        return s
    JOB.log("设备档案 Web 登录失败：%s" % msg, "warn")
    m = _re.search(r"剩余\s*(\d+)", str(msg))
    wait = (int(m.group(1)) + 5) if m else 45   # 锁定就等解锁后 5 秒再试
    _WEB_SESS["s"] = None
    _WEB_SESS["ip"] = ip
    _WEB_SESS["retry_t"] = now + min(wait, 900)
    return None

def _web_device_fallback(ip, _retried=False):
    """Web 后台登录态补全（2026-12-27 实测 U10S Pro：ZXIC 设备无 getprop/dumpsys，
    型号/固件/网络/SIM/信号/电量全部走 goform 接口，均已真机验证）"""
    s = _web_session(ip)
    if s is None:
        return {}
    d = s._cmd(["hardware_version", "web_version", "wa_inner_version", "imei"], no_cache=True)
    time.sleep(0.3)
    d.update({k: v for k, v in s._cmd(["network_type", "ppp_status",
             "wan_active_band", "wan_active_channel"], no_cache=True).items()})
    time.sleep(0.3)
    d.update({k: v for k, v in s._cmd(["signalbar", "lte_rsrp", "battery_value",
             "battery_charging", "sim_imsi"], no_cache=True).items()})
    time.sleep(0.3)
    d.update({k: v for k, v in s._cmd(["system_uptime", "lan_ipaddr"], no_cache=True).items()})
    def g(k):
        v = d.get(k)
        return str(v).strip() if v not in (None, "") else ""
    # 个别批次偶发缺项，补采一次（小请求实测稳定）
    miss = [k for k in ("hardware_version", "wan_active_band", "wan_active_channel")
            if not g(k)]
    if miss:
        time.sleep(0.5)
        d.update({k: v for k, v in s._cmd(miss, no_cache=True).items()})
        def g(k):  # 补采后刷新取值
            v = d.get(k)
            return str(v).strip() if v not in (None, "") else ""
    out = {}
    if g("hardware_version"): out["model"] = g("hardware_version")
    if g("web_version"):      out["buildid"] = g("web_version")
    if g("wa_inner_version"): out["buildno"] = g("wa_inner_version")
    if g("imei"):             out["serialno"] = g("imei")
    if g("battery_value"):    out["battery"] = g("battery_value")
    if g("network_type"):     out["nettype"] = g("network_type")
    if g("sim_imsi"):
        out["imsi"] = g("sim_imsi")
        out["sim"] = "已插卡在线"
    if g("wan_active_band"):
        out["band"] = g("wan_active_band") + (" · CH%s" % g("wan_active_channel")
                                              if g("wan_active_channel") else "")
    if g("signalbar"):
        out["signal"] = "%s 格" % g("signalbar") + (" · RSRP %s dBm" % g("lte_rsrp")
                                                    if g("lte_rsrp") else "")
    if g("ppp_status"):
        out["ppp"] = {"ppp_connected": "已连接", "ppp_dailing": "拨号中",
                      "ppp_disconnect": "未连接"}.get(g("ppp_status"), g("ppp_status"))
    if g("battery_charging"):
        # 2=已充满 已实测核验（sysfs Full + 电量 100%）；0/1 按中兴固件惯例映射
        out["charging"] = {"0": "充电中", "1": "未充电", "2": "已充满"}.get(
            g("battery_charging"), g("battery_charging"))
    if g("system_uptime"):
        try:
            sec = int(float(g("system_uptime")))
            out["uptime"] = "%dd %02d:%02d" % (sec // 86400, (sec % 86400) // 3600, (sec % 3600) // 60)
        except Exception:
            pass
    if g("lan_ipaddr"):
        out["ips"] = g("lan_ipaddr")
    # 关键字段（型号/频段）仍缺：先验证会话是否真的还有效——
    # 设备锁定/会话失效时所有 cmd 都返回空，那不是「会话污染」，踢会话只会白耗登录窗口
    if not _retried and (not out.get("model") or not out.get("band")) \
            and time.time() - _WEB_SESS.get("kick_t", 0.0) > 120:
        alive = ""
        try:
            alive = str(s._cmd(["web_version"], no_cache=True).get("web_version") or "").strip()
        except Exception:
            pass
        if alive:   # 会话活着但个别字段缺失 → 才值得踢会话复采
            _WEB_SESS["kick_t"] = time.time()
            JOB.log("设备档案：Web 会话响应缺字段，踢会话重登复采", "warn")
            _WEB_SESS.update(s=None, ok_t=0.0, retry_t=0.0)
            return _web_device_fallback(ip, _retried=True)
        # 会话已失效/设备锁定：静默冷却，等解锁后自然恢复
        _WEB_SESS.update(s=None, ok_t=0.0)
        _WEB_SESS["retry_t"] = time.time() + 60
        return out
    if not out:
        # 采集全空：丢会话并冷却 60 秒再重登。绝不能下个轮询立刻重登——
        # 该固件连续 LOGIN 失败 3 次即锁 300 秒（2026-12-27 实测教训）
        _WEB_SESS.update(s=None, ok_t=0.0)
        _WEB_SESS["retry_t"] = time.time() + 60
        JOB.log("设备档案：Web 采集为空（会话过期或互踢），60 秒后自动重登", "warn")
    return out

def device_info(force=False):
    now = time.time()
    if not force and now - _DEV_INFO_CACHE["t"] < 8:
        return _DEV_INFO_CACHE["data"]
    with _DEV_INFO_LOCK:
        # 双重检查：另一线程可能已在锁内完成采集
        now = time.time()
        if not force and now - _DEV_INFO_CACHE["t"] < 8:
            return _DEV_INFO_CACHE["data"]
        info = {}
        # ---- 主通道：Web 后台登录态（2026-12-28 重构，依用户要求不走 ADB 也可采集）----
        # 实测 U10S Pro：型号/固件/版本标识/IMEI/IMSI/SIM/网络/频段/信号/数据连接/
        # 电量/充电/运行时长/设备 IP 全部可从 goform 接口取得，ADB 仅补内存与存储
        web_extra = {}
        net = _net_probe()
        if net["reachable"]:
            try:
                web_extra = _web_device_fallback(net["ip"])
            except Exception:
                web_extra = {}
        info.update(web_extra)
        # ---- 品牌：USB VID 是可靠来源（19D2 = 中兴通讯官方 VID），Web/ADB 双通道通用。
        #      不用 uname -n——ZXIC 内核主机名出厂为 "demo"（SDK 默认值），不是品牌 ----
        try:
            if not info.get("brand") and any(u.get("vid", "").upper() == "19D2" for u in (usb_enum_online() or [])):
                info["brand"] = "中兴 ZTE"
        except Exception:
            pass
        # ---- 可选补充：ADB 通道（无设备/未开启时全部跳过，采集耗时 <1 秒）----
        adb_ok = False
        try:
            rc, out = _adb(["devices"], timeout=4)
            for line in (out or "").splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1] == "device":
                    adb_ok = True
                    break
        except Exception:
            pass
        if adb_ok:
            # 系统属性一次拉取，再本地解析（Android 类设备）
            props = _probe("getprop", timeout=8)
            parsed = {}
            for line in props.splitlines():
                if "]: [" in line:
                    k, _, v = line.partition("]: [")
                    parsed[k.strip()] = v.rstrip("]").strip()
            want = {
                "ro.product.brand": "brand", "ro.product.model": "model",
                "ro.product.device": "device", "ro.serialno": "serialno",
                "ro.build.version.release": "android", "ro.build.display.id": "buildid",
                "ro.build.version.incremental": "buildno", "gsm.sim.state": "sim",
                "gsm.network.type": "nettype", "wifi.interface": "wifiif",
                "ro.build.date": "builddate",
            }
            for k, field in want.items():
                v = parsed.get(k, "")
                if v and not info.get(field):
                    info[field] = v
            # 电量 / 充电状态
            for line in _probe("dumpsys battery").splitlines():
                s = line.strip()
                if s.startswith("level:") and not info.get("battery"):
                    info["battery"] = s.split(":", 1)[1].strip()
                elif s.startswith("status:") and not info.get("charging"):
                    info["charging"] = s.split(":", 1)[1].strip()
            # 存储用户区 / 内存：仅 ADB 可采集（ZXIC 老内核无 MemAvailable，回落 MemFree）
            df = _probe("df -h /mnt/userdata", timeout=4)
            if len([x for x in df.splitlines() if x.strip()]) < 2:
                df = _probe("df -h /data")
            dfl = [x.strip() for x in df.splitlines() if x.strip()]
            if len(dfl) >= 2:
                info["storage"] = dfl[-1]
            memfree = memtotal = ""
            for line in _probe("head -4 /proc/meminfo").splitlines():
                if line.startswith("MemTotal:"):
                    memtotal = line.split(":", 1)[1].strip()
                elif line.startswith("MemAvailable:"):
                    memfree = line.split(":", 1)[1].strip()
                elif line.startswith("MemFree:"):
                    memfree = memfree or line.split(":", 1)[1].strip()
            if memtotal:
                info["memtotal"] = memtotal
            if memfree:
                info["memfree"] = memfree
            # 本机 IP（ADB 可见全部网卡地址，比 Web 的 lan_ipaddr 更全）
            ips = []
            for line in _probe("ip -4 addr 2>/dev/null | grep -o 'inet [0-9.]*'").splitlines():
                v = line.strip().replace("inet ", "")
                # 只接受合法 IPv4，过滤 adb 报错行（如 no devices/emulators found）
                parts = v.split(".")
                if len(parts) == 4 and all(x.isdigit() and 0 <= int(x) <= 255 for x in parts) and not v.startswith("127."):
                    ips.append(v)
            if ips:
                info["ips"] = " ".join(ips[:4])
            # 运行时长（秒）——Web 已有 system_uptime 时以 Web 为准
            if not info.get("uptime"):
                up = _probe("cat /proc/uptime").split()
                if up:
                    try:
                        sec = int(float(up[0]))
                        info["uptime"] = "%dd %02d:%02d" % (sec // 86400, (sec % 86400) // 3600, (sec % 3600) // 60)
                    except Exception:
                        pass  # adb 报错时留空，不把错误信息当数据展示
            # 充电状态 sysfs 兜底（ZXIC 无 dumpsys）
            if not info.get("charging"):
                chg = _probe("cat /sys/class/power_supply/battery/status 2>/dev/null"
                             " || cat /sys/class/power_supply/charger/status", timeout=4)
                if chg and "not found" not in chg and "error" not in chg.lower():
                    info["charging"] = {"Charging": "充电中", "Full": "已充满",
                                        "Discharging": "放电中", "Not charging": "未充电"}.get(chg, chg)
            if not info.get("battery"):
                cap = _probe("cat /sys/class/power_supply/battery/capacity", timeout=4)
                if cap.isdigit():
                    info["battery"] = cap
        _DEV_INFO_CACHE["t"] = time.time()
        _DEV_INFO_CACHE["data"] = info
        return info

_NET_CACHE = {"t": 0.0, "ip": "", "data": None}

def _net_probe(ip="192.168.0.1"):
    """Web 后台可达性：ADB 未开启时也能判断设备是否在线（5 秒缓存，避免 1.2s 状态轮询每次都阻塞探测）"""
    now = time.time()
    if _NET_CACHE["data"] is not None and _NET_CACHE["ip"] == ip and now - _NET_CACHE["t"] < 5:
        return _NET_CACHE["data"]
    try:
        with urllib.request.urlopen("http://%s/" % ip, timeout=2) as r:
            data = {"reachable": True, "ip": ip, "status": r.status}
    except Exception as e:
        data = {"reachable": False, "ip": ip, "error": str(e)}
    _NET_CACHE["t"] = now
    _NET_CACHE["ip"] = ip
    _NET_CACHE["data"] = data
    return data

# ---------------- 真机 Web 后台会话（2026-12-08 抓包复刻） ----------------
# 关键事实（实测得出，勿再走弯路）：
#   1. 固件 WEB_ATTR_IF_SUPPORT_SHA256=2，密码 = SHA256(SHA256(明文)+LD)，输出【大写】hex
#   2. LD 是设备动态下发的，每次会话都不同，必须先 GET cmd=LD 取当前值再算；LD 常为空串
#   3. 所有 set 请求必须带 AD=SHA256(SHA256(rd0+rd1)+RD)，rd0=wa_inner_version, rd1=cr_version
#   4. 必须先登录主后台 goformId=LOGIN 建立会话，再 DEVELOPER_OPTION_LOGIN，最后 DEVICE_MODE_SET
#   5. isTest 在真机前端是字符串 "false"；登录锁定后所有请求都返回 failure，与密码无关
class ZteWebSession(object):
    def __init__(self, ip="192.168.0.1", log=None):
        self.ip = ip
        self.base = "http://%s" % ip
        self.log = log or (lambda m, k="info": None)
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        self.headers = {
            "User-Agent": UA,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": self.base + "/index.html",
            "X-Requested-With": "XMLHttpRequest",
        }
        # GET 也必须带浏览器 UA，否则设备对 cmd=LD 返回空串（实测）
        self.opener.addheaders = [("User-Agent", UA),
                                  ("Referer", self.base + "/index.html")]

    @staticmethod
    def _sha(s):
        return hashlib.sha256(s.encode("utf-8")).hexdigest().upper()

    def get(self, path, timeout=8):
        try:
            with self.opener.open(self.base + path, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except Exception as e:
            return -1, str(e)

    def post(self, data, path="/goform/goform_set_cmd_process", timeout=8):
        try:
            req = urllib.request.Request(
                self.base + path,
                data=urllib.parse.urlencode(data).encode("ascii"),
                headers=self.headers)
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except Exception as e:
            return -1, str(e)

    def _cmd(self, names, no_cache=False):
        q = "isTest=false&multi_data=1&cmd=" + urllib.parse.quote(",".join(names))
        if no_cache:
            q += "&_=%d" % int(time.time() * 1000)
        st, body = self.get("/goform/goform_get_cmd_process?" + q)
        try:
            return json.loads(body)
        except Exception:
            return {}

    def _params(self):
        # LD/RD 是动态一次性随机数，必须带 _=<时间戳> 实时取，否则设备返回空串
        d = self._cmd(["wa_inner_version", "cr_version", "LD", "RD"], no_cache=True)
        self.rd0 = d.get("wa_inner_version", "")
        self.rd1 = d.get("cr_version", "")
        self.ld = d.get("LD", "")
        self.rd = d.get("RD", "")
        return d

    def _ad(self):
        return self._sha(self._sha(self.rd0 + self.rd1) + self.rd)

    def open(self):
        self.get("/")
        self._params()

    def _fresh_ld(self):
        """真机登录前单独取 LD：必须是 cmd=LD&_=<时间戳>，不能带 multi_data，否则返回空串"""
        self.open()
        st, body = self.get("/goform/goform_get_cmd_process?isTest=false&cmd=LD&_=%d"
                            % int(time.time() * 1000))
        try:
            self.ld = json.loads(body).get("LD", "")
        except Exception:
            self.ld = ""
        return self.ld

    def login(self, password="admin"):
        """登录主后台；返回 (ok, 说明)"""
        self.open()
        # 检测锁定
        lock = self._cmd(["login_lock_time", "psw_fail_num_str"])
        lt = str(lock.get("login_lock_time", "") or "").strip()
        # 设备未锁定时返回 -1 或空；只有正数才表示剩余锁定秒数
        locked = False
        try:
            locked = int(float(lt)) > 0
        except Exception:
            locked = bool(lt) and lt not in ("0", "-1", "false")
        if locked:
            return False, "设备登录已锁定（剩余 %s 秒），请等待解锁后重试" % lt
        ld = self._fresh_ld()                            # 必须实时取，且每次都会变
        pwd = self._sha(self._sha(password) + ld)        # LOGIN 不需要 AD
        self.log("LD=%s..." % (ld[:12] if ld else "(空)"))
        st, body = self.post({"goformId": "LOGIN", "isTest": "false", "password": pwd})
        ok = '"result":"0"' in body.replace(" ", "") or '"result":0' in body.replace(" ", "")
        if not ok:
            # LD 时效竞态（2026-12-27 实测）：偶发登录失败并非密码错误，用全新 LD 重算再试一次
            ld = self._fresh_ld()
            st, body = self.post({"goformId": "LOGIN", "isTest": "false",
                                  "password": self._sha(self._sha(password) + ld)})
            ok = '"result":"0"' in body.replace(" ", "") or '"result":0' in body.replace(" ", "")
        if not ok:
            return False, "主后台登录失败：%s（密码或锁定状态不符）" % body[:120]
        self.log("✔ 主后台登录成功", "ok")
        return True, body

    def developer_login(self, password="admin"):
        """登录开发者选项；返回 (ok, 说明)"""
        self._params()
        pwd = self._sha(self._sha(password) + self.ld)
        st, body = self.post({"goformId": "DEVELOPER_OPTION_LOGIN",
                              "isTest": "false", "password": pwd, "AD": self._ad()})
        ok = '"result":"0"' in body.replace(" ", "") or "success" in body.lower()
        if not ok:
            return False, "开发者选项登录失败：%s" % body[:120]
        self.log("✔ 开发者选项登录成功", "ok")
        return True, body

    def dev_status(self):
        return self._cmd(["developer_option_loginfo"]).get("developer_option_loginfo", "")

    def port_mode(self):
        d = self._cmd(["device_mode_get"])
        return "NORMAL" if d.get("device_mode") == "0" else "DEBUG"

    def set_port_mode(self, mode="DEBUG"):
        """切端口模式；mode ∈ NORMAL/DEBUG/DOWNLOAD"""
        self._params()
        st, body = self.post({"goformId": "DEVICE_MODE_SET", "isTest": "false",
                              "TypeCmd": mode, "AD": self._ad()})
        ok = "success" in body.lower()
        return ok, body

PID_LABELS = {
    "1403": "正常固件/RNDIS 网卡",
    "0581": "正常固件 DEMO/RNDIS 网卡",
    "1225": "zloader 下载窗口",
    "0256": "Bootrom（短接 BOOT pad）",
    "0548": "U 盘存储",
}

_PNP_CACHE = {"t": 0.0, "data": []}

def _pnp_refresh():
    """后台刷新在线 USB 设备；Get-PnpDevice 冷启动可达 7~10s，不能阻塞状态接口"""
    ps = ("Get-PnpDevice -ErrorAction SilentlyContinue | "
          "Where-Object { $_.InstanceId -match 'VID_19D2' -and $_.Status -eq 'OK' } | "
          "ForEach-Object { $_.InstanceId + '|' + $_.FriendlyName }")
    while True:
        try:
            p = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps],
                               capture_output=True, timeout=20, text=True, errors="replace",
                               creationflags=NO_WINDOW)
            out = []
            for ln in (p.stdout or "").splitlines():
                if "|" not in ln:
                    continue
                inst, _, name = ln.partition("|")
                m = _re.search(r"PID_([0-9A-Fa-f]{4})", inst)
                if not m:
                    continue
                pid = m.group(1).upper()
                out.append({"vid": "19D2", "pid": pid, "instance": inst,
                            "name": name.strip(), "port": "",
                            "label": PID_LABELS.get(pid, "未知形态")})
            _PNP_CACHE["data"] = out
            _PNP_CACHE["t"] = time.time()
        except Exception:
            pass
        time.sleep(5)

if os.name == "nt":
    threading.Thread(target=_pnp_refresh, daemon=True).start()

def usb_enum_online():
    """返回当前在线(Status=OK)的 VID_19D2 设备缓存，零阻塞"""
    return list(_PNP_CACHE["data"])

def detect_channels(adb_devices):
    """多通道汇总：ADB / Web / USB / 形态识别 / 可用路径建议"""
    usb = usb_enum_online()
    net = _net_probe()
    pids = sorted(set(x["pid"] for x in usb))
    # 只有 state=device 才算 ADB 真正可用；unauthorized/offline 单独提示
    adb_ok = [d for d in adb_devices if d.get("state") == "device"]
    adb_bad = [d for d in adb_devices if d.get("state") != "device"]
    if adb_ok:
        adb_detail = "在线：" + ", ".join(d["serial"] for d in adb_ok[:3])
    elif adb_bad:
        adb_detail = "设备存在但状态=%s（未授权/离线，检查设备端授权弹窗）" % adb_bad[0]["state"]
    else:
        adb_detail = "未开启（多数设备出厂默认关闭）"
    channels = [
        {"key": "adb", "label": "ADB 调试通道", "ok": bool(adb_ok),
         "detail": adb_detail},
        {"key": "web", "label": "Web 后台通道", "ok": net["reachable"],
         "detail": (net["ip"] + " 可达") if net["reachable"] else "不可达"},
        {"key": "usb", "label": "USB 枚举", "ok": bool(usb),
         "detail": (", ".join("PID_%s %s" % (p, PID_LABELS.get(p, "未知")) for p in pids))
                   if pids else "无 VID_19D2 设备"},
    ]
    if "0256" in pids:
        mode, mode_label = "bootrom", "Bootrom 模式"
        advice = "短接已生效，走「刷机研究」Bootrom 载入；ADB 功能不可用。"
    elif "1225" in pids:
        mode, mode_label = "zloader", "zloader 下载窗口"
        advice = "下载窗口已出现，走 MF936/刷机工具；ADB 功能不可用。"
    elif adb_ok:
        mode, mode_label = "adb", "ADB 调试模式"
        advice = "ADB 类功能全部可用：去控 / 隐藏功能 / 备份 / 刷入等。"
    elif pids:
        mode, mode_label = "usb", "USB 已识别（ADB 未开）"
        advice = "设备 USB 已识别但 ADB 未开；可走 Web 后台通道，或先在后台「开发者选项」开启 USB 调试。"
    elif net["reachable"]:
        mode, mode_label = "web", "Web 后台在线"
        advice = "设备网络在线；可走 Web 后台通道（AT / 开发者选项），ADB 功能不可用。"
    else:
        mode, mode_label = "none", "未检测到设备"
        advice = "检查数据线 / 供电 / 驱动；或到「刷机研究」扫描 fastboot / 9008。"
    return {"channels": channels, "mode": mode, "modeLabel": mode_label,
            "advice": advice, "usb": usb, "network": net}

def sh(cmd):
    """adb shell 单条命令，原样回显日志；失败必须抛出，禁止假成功"""
    JOB.log("$ adb shell %s" % cmd, "cmd")
    rc, out = _adb(["shell", cmd])
    if out:
        for line in out.splitlines():
            JOB.log(line)
    if rc != 0:
        # grep 无匹配返回 1 属正常流程，其余非零一律视为失败
        is_grep = cmd.lstrip().startswith("grep") or " | grep" in cmd
        if not (is_grep and rc == 1):
            raise RuntimeError("命令失败(rc=%d)：%s" % (rc, cmd))
    return rc

def seq(cmds):
    for c in cmds:
        sh(c)

def require_device():
    rc, out = _adb(["get-state"])
    if rc != 0:
        raise RuntimeError("ADB 未连接设备，请先插入随身WiFi并开启调试模式")

def push(local, remote):
    JOB.log("$ adb push %s -> %s" % (local, remote), "cmd")
    rc, out = _adb(["push", local, remote], timeout=300)
    JOB.log(out)
    return rc

# ---------------- 十二项功能（逐条移植自 工具箱.bat） ----------------
def t_unlock_hidden(params=None):
    require_device()
    sh("mount -o remount,rw /")
    seq([
        r"""sed -i 's#data-bind=\"visible: hasSms#data-bind=\"hasSms#g' /etc_ro/web/subpg/main.html""",
        r"""sed -i 's#data-bind=\"visible: hasSms#data-bind=\"hasSms#g' /etc_ro/web/tmpl/home.html""",
        r"""sed -i 's#data-bind=\"visible: hasParentalControl#data-bind=\"hasParentalControl#g' /etc_ro/web/subpg/main.html""",
        r"""sed -i 's#data-bind=\"visible: hasParentalControl#data-bind=\"hasParentalControl#g' /etc_ro/web/tmpl/home.html""",
        r"""sed -i 's#data-bind=\"visible: hasSystermStatue#data-bind=\"hasSystermStatue#g' /etc_ro/web/tmpl/home.html""",
        r"""sed -i 's#text-center traffic_control_container\" data-bind=\"visible: #text-center traffic_control_container\" data-bind=\"#g' /etc_ro/web/subpg/main.html""",
        r"""sed -i 's#text-center traffic_control_container\" data-bind=\"visible: #text-center traffic_control_container\" data-bind=\"#g' /etc_ro/web/tmpl/home.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/subpg/adm_others.html""",
        r"""sed -i 's#data-bind=\"visible: hide_shutdown\"#data-bind=\"hide_shutdown\"#g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's#data-bind=\"visible: turnOffSupport\"#data-bind=\"turnOffSupport\"#g' /etc_ro/web/subpg/adm_others.html""",
        r"""sed -i 's#data-bind=\"visible: fastbootSupport\"#data-bind=\"fastbootSupport\"#g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's#data-bind=\"visible: fastbootSupport\"#data-bind=\"fastbootSupport\"#g' /etc_ro/web//tmpl/adm/others.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/subpg/wifi_sleep_mode.html""",
        r"""sed -i 's#data-bind=\"visible: showTSWDiv\"#data-bind=\"showTSWDiv\"#g' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i 's#data-bind=\"visible: showTSWDiv\"#data-bind=\"showTSWDiv\"#g' /etc_ro/web/subpg/wifi_sleep_mode.html""",
        r"""sed -i 's#data-bind=\"visible: hasUrlFilter\"#data-bind=\"hasUrlFilter\"#g' /etc_ro/web/tmpl/firewall/firewall.html""",
        r"""sed -i 's#data-bind=\"visible: hasUrlFilter\"#data-bind=\"hasUrlFilter\"#g' /etc_ro/web/subpg/firewall.html""",
        r"""sed -i 's#data-bind=\"visible: hasAPStation\"#data-bind=\"hasAPStation\"#g' /etc_ro/web/subpg/wifi_main.html""",
        r"""sed -i 's#data-bind=\"visible: hasAPStation\"#data-bind=\"hasAPStation\"#g' /etc_ro/web/tmpl/wifi/wifi_main.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/tmpl/network/dial_setting.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/tmpl/network/net_lockband.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/tmpl/network/net_lockpci.html""",
        r"""sed -i 's#data-bind=\"visible:superuer\"#data-bind=\"superuer\"#g' /etc_ro/web/subpg/adm_others.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/subpg/firewall.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/tmpl/firewall/firewall.html""",
        r"""sed -i 's#li class=\"active\" data-bind=\"visible:#li class=\"active\" data-bind=\"#g' /etc_ro/web/subpg/firewall.html""",
        r"""sed -i 's#li class=\"active\" data-bind=\"visible:#li class=\"active\" data-bind=\"#g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's/\" imei_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/firewall/firewall.html""",
        r"""sed -i 's/\" imei_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's/\" EsimSim_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/firewall/firewall.html""",
        r"""sed -i 's/\" EsimSim_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's/\"hasTelnetd()=='\''root'\'' \"/hsa/g' /etc_ro/web/tmpl/firewall/firewall.html""",
        r"""sed -i 's/\"hasTelnetd()=='\''root'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i '/USSD/d' /etc_ro/web/tmpl/firewall/firewall.html""",
        r"""sed -i '/USSD/d' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's/\" ttl_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/firewall/firewall.html""",
        r"""sed -i 's/\" ttl_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's#li class=\"active\" data-bind=\"visible:#li class=\"active\" data-bind=\"#g' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i 's/\" imei_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i 's/\" EsimSim_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i 's/\"hasTelnetd()=='\''root'\'' \"/hsa/g' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i '/USSD/d' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i '/TTL/d' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i '/TTL/d' /etc_ro/web/tmpl/adm/others.html""",
        r"""sed -i 's/\" ttl_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/wifi/sleep_mode.html""",
        r"""sed -i 's#li data-bind=\"visible:#li data-bind=\"#g' /etc_ro/web/tmpl/adm/lan.html""",
        r"""sed -i 's#li class=\"active\" data-bind=\"visible:#li class=\"active\" data-bind=\"#g' /etc_ro/web/tmpl/adm/lan.html""",
        r"""sed -i 's/\" imei_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/lan.html""",
        r"""sed -i 's/\" EsimSim_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/lan.html""",
        r"""sed -i 's/\"hasTelnetd()=='\''root'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/lan.html""",
        r"""sed -i '/USSD/d' /etc_ro/web/tmpl/adm/lan.html""",
        r"""sed -i '/TTL/d' /etc_ro/web/tmpl/adm/lan.html""",
        r"""sed -i 's/\" ttl_enable()=='\''1'\'' \"/hsa/g' /etc_ro/web/tmpl/adm/lan.html""",
    ])

def t_install_atweb(params=None):
    require_device()
    src = os.path.join(ZTE, "atweb")
    if not os.path.isfile(src):
        raise RuntimeError("未找到 atweb 程序文件（ZTEWIFI 目录）")
    sh("mount -o remount,rw /")
    push(src, "/sbin")
    sh("chmod +x /sbin/atweb")
    JOB.log("· 植入 atweb 后台入口", "step")
    seq([
        r"""sed -i '/atweb/d' /etc/rc""",
        r"""sed -i '/sleep 10/d' /etc/rc""",
        r"""sed -i '/sleep 5/d' /etc/rc""",
        r"""sed -i '/atweb/d' /sbin/rm_dev.sh""",
        r"""sed -i '/sleep/d' /sbin/rm_dev.sh""",
        r"""rm -rf /etc_ro/web/at.html""",
        r"""sed -i '/atweb/d' /etc_ro/web/i18n/Messages_zh-cn.properties""",
        r"""sed -i 's#http://192.168.0.1:9090/at.html#http://www.demo.com#g' /etc_ro/web/index.html""",
        r"""sed -i 's#http://192.168.0.1:9090/at.html#https://opensource.ztedevices.com#g' /etc_ro/web/index.html""",
        r"""sed -i 's#href=\"http://192.168.0.1:9090/at.html#href=\"\#network_settings#g' /etc_ro/web/tmpl/home.html""",
        r"""sed -i 's#http://www.demo.com#http://192.168.0.1:8080#g' /etc_ro/web/index.html""",
        r"""sed -i 's#https://opensource.ztedevices.com#http://192.168.0.1:8080#g' /etc_ro/web/index.html""",
        r"""sed -i 's#open_source_licenses#atweb#g' /etc_ro/web/index.html""",
        r"""sed -i 's#!--span data-trans=\"vertical_bar#span data-trans=\"vertical_bar#g' /etc_ro/web/index.html""",
        r"""sed -i 's#a--#a#g' /etc_ro/web/index.html""",
        r"""sed -i 's#href=\"\#network_settings#href=\"http://192.168.0.1:8080#g' /etc_ro/web/tmpl/home.html""",
        r"""sed -i 's/data-trans=\"network_settings/data-trans=\"atweb/g' /etc_ro/web/tmpl/home.html""",
        r"""sed -i 's#visible: hasNetworkSettings#hasNetworkSettings#g' /etc_ro/web/tmpl/home.html""",
        r"""echo 'atweb = 调试工具' >> /etc_ro/web/i18n/Messages_zh-cn.properties""",
    ])
    JOB.log("· 配置开机自启", "step")
    seq([
        r"""echo 'sleep 10' >> /etc/rc""",
        r"""echo '/sbin/atweb &' >> /etc/rc""",
        r"""cat /etc/rc | grep atweb""",
    ])

def t_decontrol(params=None):
    require_device()
    src = os.path.join(ZTE, "rm_dev.sh")
    if not os.path.isfile(src):
        raise RuntimeError("未找到 rm_dev.sh（ZTEWIFI 目录）")
    sh("mount -o remount,rw /")
    push(src, "/sbin")
    sh("chmod +x /sbin/rm_dev.sh")
    JOB.log("· 删除管控自启文件", "step")
    seq([
        r"""sed -i 's#iccid_check#iccid#g' /etc/rc""",
        r"""sed -i 's#tc_tbf#bf#g' /etc/rc""",
        r"""sed -i 's#start_telnetd#ntd#g' /etc/rc""",
        r"""rm -rf /bin/terminal_mgmt""",
        r"""rm -rf /sbin/aliyun_thing""",
        r"""rm -rf /sbin/aliyun_mqtt""",
        r"""rm -rf /etc_ro/web/tcpdump.pcap""",
    ])
    JOB.log("· 通用 NV 去控写入", "step")
    seq([
        r"""nv set mqtt_host=baidu.com""",
        r"""nv set fota_updateMode=0""",
        r"""nv set os_url=http://baidu.com""",
        r"""nv set lpa_trigger_host=baidu.com""",
        r"""nv set safecare_hostname=http://baidu.com""",
        r"""nv set safecare_mobsite=http://baidu.com""",
        r"""rm -rf /bin/iccid_check""",
        r"""rm -rf /bin/terminal_mgmt""",
        r"""rm -rf /sbin/aliyun_thing""",
        r"""rm -rf /sbin/aliyun_mqtt""",
        r"""nv set tc_enable=0""",
        r"""nv set HideSSID=0""",
        r"""nv set old_limitspeed=1024000""",
        r"""nv set dhcpDNS=114.114.114.114""",
        r"""nv set band_select_enable=1""",
        r"""nv set dns_manual_func_enable=1""",
        r"""nv set tr069_func_enable=0""",
        r"""nv set ussd_enable=1""",
        r"""nv set terminal_mgmt_enable=0""",
        r"""nv set nofast_port=""",
        r"""nv set TM_SERVER_NAME=baidu.com""",
        r"""nv set alk_sim_select=0""",
        r"""nv set alk_sim_current=1""",
        r"""nv set sim_switch=1""",
        r"""nv set sim_auto_switch_enable=0""",
        r"""nv set sim_current_type=0""",
        r"""nv set fl_autoswitchsim=0""",
        r"""nv set tw_fota_dm=0""",
        r"""nv set dm_enable=0""",
        r"""nv set aliyunthing_mode=0""",
        r"""nv set v3t_net_limit=0""",
        r"""nv set lock_network_status=unlock""",
        r"""nv set tc_enable=0""",
        r"""nv set fota_request_host=baidu.com""",
        r"""nv set remo_fota_request_host=baidu.com""",
        r"""nv set remo_dm_report_time=114514""",
        r"""nv set remo_dm_request_host=baidu.com""",
        r"""nv set remo_mqtt_request_host=baidu.com""",
        r"""nv set remo_ctiot_enable=0""",
        r"""nv set remo_mqtt_app_enable=0""",
        r"""nv set remo_dm_switch=0""",
        r"""nv set remo_usblan0_status=0""",
        r"""nv set fota_dm_enable=0""",
        r"""nv set remo_dm_main_enable=0""",
        r"""nv set limit_close_wifi=0""",
        r"""nv set remo_flow_mgmt_enable=0""",
        r"""nv set remo_mqtt_enable=0""",
        r"""nv set remo_mqtt_dev_enable=0""",
        r"""nv set remo_fota_se_enable=0""",
        r"""nv set remo_fota_wa=baidu.com""",
        r"""nv set remo_fota_watchdog_enable=0""",
        r"""nv set FOTA_SERVER_URL=baidu.com""",
        r"""nv set need_support_sms=yes""",
        r"""nv set fota_need_user_confirm_update=0""",
        r"""rm -rf /sbin/yiming_1028.sh""",
        r"""rm -rf /sbin/ip_ratelimit.sh""",
        r"""rm -rf /sbin/tc_tbf.sh""",
        r"""nv save""",
    ])

def t_enable_sms(params=None):
    require_device()
    src = os.path.join(ZTE, "menu.js")
    if not os.path.isfile(src):
        raise RuntimeError("未找到 menu.js（ZTEWIFI 目录）")
    sh("mount -o remount,rw /")
    sh("nv set need_support_sms=yes")
    push(src, "/etc_ro/web/js/config/ufi/mf93d")
    sh("chmod +x /etc_ro/web/js/config/ufi/mf93d/menu.js")

def t_reboot(params=None):
    require_device()
    sh("mount -o remount,rw /")
    sh("reboot")
    JOB.log("重启命令已发送，设备约 30 秒后恢复", "ok")

def t_fix_keypad(params=None):
    """修复屏幕按键失灵（qtui 提示页状态机劫持 bug）：温和重启 qtui，按键立即恢复"""
    require_device()
    # 变量拼接防 grep 自匹配；温和终止 → 兜底强杀 → 双 fork 重拉（须 cd /，实测必需）→ 验证
    sh("K=zte_topsw_qt; killall ${K}ui 2>/dev/null; sleep 3; killall -9 ${K}ui 2>/dev/null; sleep 2; ( cd /; /bin/${K}ui >/dev/null 2>&1 & ); sleep 3; ps | grep '[z]${K}ui'")
    JOB.log("qtui 已重启，屏幕按键应已恢复（屏幕会黑几秒重新绘制，属正常现象）", "ok")

# ---------------- 短信转发多通道基础设施（2026-12-08） ----------------
# 原始模板（42 字节，设备端 alice-pusher-bot 内唯一一处）
ORIG_TMPL        = b'{"msgtype":"text","text":{"content":"%s"}}'
_PUSHER_SRC      = os.path.join(ZTE, "alice-pusher-bot") if ZTE else ""
_PUSHER_PATCHED  = os.path.join(BASE, "runtime", "alice-pusher-patched.bin")
RELAY_CFG_PATH   = os.path.join(BASE, "sms_relay.json")

_KEY_RE   = _re.compile(r"^[A-Za-z0-9_\-]{6,64}$")   # SendKey / Bark Key
_TOPIC_RE = _re.compile(r"^[A-Za-z0-9_\-]{1,15}$")   # ntfy topic（≤15 字符，保证模板塞得进 42 字节）

def _patch_pusher(tmpl):
    """生成替换 JSON 模板后的推送程序（同长度补丁，不足补尾部空格）"""
    if not os.path.isfile(_PUSHER_SRC):
        raise RuntimeError("未找到 alice-pusher-bot：%s" % _PUSHER_SRC)
    if b"%s" not in tmpl or tmpl.count(b"%s") != 1:
        raise RuntimeError("补丁模板必须且只能含一个 %%s 占位")
    if len(tmpl) > len(ORIG_TMPL):
        raise RuntimeError("补丁模板超长(%d>%d 字节)，无法就地替换" % (len(tmpl), len(ORIG_TMPL)))
    with open(_PUSHER_SRC, "rb") as f:
        data = f.read()
    n = data.count(ORIG_TMPL)
    if n != 1:
        raise RuntimeError("推送程序模板定位异常（命中 %d 处），为安全中止补丁" % n)
    i = data.find(ORIG_TMPL)
    padded = tmpl + b" " * (len(ORIG_TMPL) - len(tmpl))
    out = data[:i] + padded + data[i + len(ORIG_TMPL):]
    os.makedirs(os.path.dirname(_PUSHER_PATCHED), exist_ok=True)
    with open(_PUSHER_PATCHED, "wb") as f:
        f.write(out)
    return _PUSHER_PATCHED

def _ch_dingtalk(p):
    return _check_url(p.get("url")), ORIG_TMPL

def _ch_wecom(p):
    # 企业微信机器人 webhook 的 JSON 格式与钉钉完全一致，无需补丁
    return _check_url(p.get("url")), ORIG_TMPL

def _ch_serverchan(p):
    key = (p.get("sendkey") or "").strip()
    if not _KEY_RE.match(key):
        raise RuntimeError("Server酱 SendKey 格式无效（应为 SCT 开头的字母数字串）")
    return "https://sctapi.ftqq.com/%s.send" % key, b'{"title":"SMS","desp":"%s"}'

def _ch_bark(p):
    key = (p.get("bark_key") or "").strip()
    if not _KEY_RE.match(key):
        raise RuntimeError("Bark 推送 Key 格式无效")
    srv = (p.get("bark_server") or "https://api.day.app").strip().rstrip("/")
    return _check_url(srv) + "/" + key, b'{"body":"%s"}'

def _ch_ntfy(p):
    topic = (p.get("ntfy_topic") or "").strip()
    if not _TOPIC_RE.match(topic):
        raise RuntimeError("ntfy topic 无效（1~15 位字母/数字/-/_，超长放不进推送程序模板）")
    srv = (p.get("ntfy_server") or "https://ntfy.sh").strip().rstrip("/")
    return _check_url(srv), b'{"topic":"%s","message":"%%s"}' % topic.encode("utf-8")

def _ch_smtp(p):
    relay_save_config(p)
    return "http://%s:%d/relay/sms" % (_lan_ip(), PORT), ORIG_TMPL

SMS_CHANNELS = {
    "dingtalk":  _ch_dingtalk,
    "wecom":     _ch_wecom,
    "serverchan": _ch_serverchan,
    "bark":      _ch_bark,
    "ntfy":      _ch_ntfy,
    "smtp":      _ch_smtp,
}
SMS_CHANNELS_LABEL = {
    "dingtalk": "钉钉机器人", "wecom": "企业微信机器人",
    "serverchan": "Server酱（微信）", "bark": "Bark（iOS）",
    "ntfy": "ntfy.sh", "smtp": "邮箱 SMTP（电脑中转）",
}

# ---- SMTP 中转（本机 8399 服务接收设备推送，转投邮箱） ----
def _lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.0.1", 80))   # UDP 不发包，仅取出口 IP
        return s.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"
    finally:
        s.close()

def _relay_cfg():
    if os.path.isfile(RELAY_CFG_PATH):
        try:
            with open(RELAY_CFG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def relay_save_config(p):
    cfg = {
        "host":  (p.get("smtp_host") or "").strip(),
        "port":  int(p.get("smtp_port") or 465),
        "ssl":   str(p.get("smtp_ssl", "true")).lower() not in ("0", "false", "no"),
        "user":  (p.get("smtp_user") or "").strip(),
        "password": (p.get("smtp_pass") or "").strip(),
        "to":    (p.get("smtp_to") or "").strip(),
    }
    if not cfg["host"] or not cfg["user"] or not cfg["password"] or not cfg["to"]:
        raise RuntimeError("SMTP 配置不完整（服务器/账号/密码/收件邮箱缺一不可）")
    if cfg["port"] < 1 or cfg["port"] > 65535:
        raise RuntimeError("SMTP 端口无效：%d" % cfg["port"])
    with open(RELAY_CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    JOB.log("SMTP 中转配置已保存（%s:%d -> %s）" % (cfg["host"], cfg["port"], cfg["to"]))
    return cfg

def _relay_extract_text(obj):
    """从各家推送 JSON 里提取短信正文（设备端固定发钉钉格式）"""
    if not isinstance(obj, dict):
        return None
    t = obj.get("text")
    if isinstance(t, dict) and isinstance(t.get("content"), str):
        return t["content"]
    for k in ("body", "desp", "message", "content", "txt"):
        if isinstance(obj.get(k), str):
            return obj[k]
    return obj.get("title") if isinstance(obj.get("title"), str) else None

def _smtp_send(cfg, content):
    msg = MIMEText(content, "plain", "utf-8")
    msg["Subject"] = "短信转发"
    msg["From"] = cfg["user"]
    msg["To"] = cfg["to"]
    if cfg.get("ssl", True):
        sm = smtplib.SMTP_SSL(cfg["host"], int(cfg["port"]), timeout=25)
    else:
        sm = smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=25)
        sm.starttls()
    try:
        sm.login(cfg["user"], cfg["password"])
        sm.sendmail(cfg["user"], [cfg["to"]], msg.as_string())
    finally:
        try:
            sm.quit()
        except Exception:
            pass

def t_sms_forward_on(params):
    # ---------------- 多通道推送（2026-12-08） ----------------
    # alice-pusher-bot 为静态 MIPS ELF，内置 mbedTLS，仅支持 https://，
    # 固定 JSON 模板 {"msgtype":"text","text":{"content":"%s"}}（42 字节，仅 1 处）。
    # 各通道通过同长度字节补丁替换模板实现（不足处补空格，JSON 解析允许尾部空白）。
    # SMTP 协议无法在设备端实现 → 经本机 8399 服务中转（/relay/sms）。
    require_device()
    ch = (params.get("channel") or "dingtalk").strip()
    if ch not in SMS_CHANNELS:
        raise RuntimeError("未知推送通道：%r" % ch)
    url, tmpl = SMS_CHANNELS[ch](params)
    src_s = os.path.join(ZTE, "strace")
    if not os.path.isfile(src_s):
        raise RuntimeError("缺少文件：%s" % src_s)
    JOB.log("· 推送通道：%s" % SMS_CHANNELS_LABEL.get(ch, ch), "step")
    if tmpl is ORIG_TMPL:
        src_a = _PUSHER_SRC
        if not os.path.isfile(src_a):
            raise RuntimeError("缺少文件：%s" % src_a)
    else:
        src_a = _patch_pusher(tmpl)
        JOB.log("· 已生成通道补丁版推送程序（模板 %d 字节）" % len(tmpl), "step")
    sh("mount -o remount,rw /")
    push(src_a, "/sbin/alice-pusher-bot")
    sh("chmod +x /sbin/alice-pusher-bot")
    push(src_s, "/sbin")
    sh("chmod +x /sbin/strace")
    JOB.log("· 清理旧配置并写入开机自启", "step")
    seq([
        r"""sed -i '/sleep 20/d' /etc/rc""",
        r"""sed -i '/\/sbin\/alice-pusher-bot/d' /etc/rc""",
        r"""sed -i '/\/sbin\/alice-pusher-bot &/d' /etc/rc""",
        r"""sed -i '/\/sbin\/strace &/d' /etc/rc""",
        r"""echo 'sleep 20' >> /etc/rc""",
        r"""echo '/sbin/alice-pusher-bot &' >> /etc/rc""",
        r"""echo '/sbin/strace &' >> /etc/rc""",
        r"""echo '/sbin/alice-pusher-bot --mode=service_start --url=%s &' >> /etc/rc""" % url,
    ])
    if ch == "smtp":
        JOB.log("注意：SMTP 中转依赖电脑开机且本工具箱服务常驻运行（8399 端口）", "err")
    JOB.log("转发地址：%s" % url, "ok")

def t_sms_forward_off(params=None):
    require_device()
    sh("mount -o remount,rw /")
    seq([
        r"""rm -rf /sbin/alice-pusher-bot""",
        r"""rm -rf /sbin/strace""",
        r"""sed -i '/sleep 20/d' /etc/rc""",
        r"""sed -i '/\/sbin\/alice-pusher-bot/d' /etc/rc""",
        r"""sed -i '/\/sbin\/alice-pusher-bot &/d' /etc/rc""",
        r"""sed -i '/\/sbin\/strace &/d' /etc/rc""",
    ])

def t_switch_sim(params=None):
    require_device()
    sh("mount -o remount,rw /")
    JOB.log("· 清除 esim 锁网残留", "step")
    seq([
        r"""sed -i '/echo 0 > \/etc\/sim_esim/d' /etc/rc""",
        r"""sed -i '/echo 0 > \/etc_rw\/sim_esim/d' /etc/rc""",
        r"""sed -i '/echo 0 > \/etc_rw\/cust_sim_esim/d' /etc/rc""",
        r"""sed -i '/alk_esim_lock_net=no/d' /etc/rc""",
        r"""sed -i '/alk_esim_lock_netflag=no/d' /etc/rc""",
        r"""echo 'echo 0 > /etc/sim_esim' >> /etc/rc""",
        r"""echo 'echo 0 > /etc_rw/sim_esim' >> /etc/rc""",
        r"""echo 'echo 0 > /etc_rw/cust_sim_esim' >> /etc/rc""",
        r"""echo 'echo 0 > /sys/tw_info/default_sim_mode' >> /etc/rc""",
        r"""echo 'echo 0 > /sys/tw_info/sim_esim' >> /etc/rc""",
        r"""echo 'nv set alk_esim_lock_net=no' >> /etc/rc""",
        r"""echo 'nv set alk_esim_lock_netflag=no' >> /etc/rc""",
    ])
    JOB.log("· NV 切卡并保存", "step")
    seq([
        r"""nv set alk_esim_lock_net=no""",
        r"""nv set sim_switch=0""",
        r"""nv set alk_esim_lock_net=no""",
        r"""nv set alk_sim_mode=1""",
        r"""nv set alk_sim_select=0""",
        r"""nv set internal_card_flag=1""",
        r"""nv set use_lock_net=no""",
        r"""nv set alk_esim_lock_netflag=no""",
        r"""nv set card_switching=0""",
        r"""nv set alk_sim_current=0""",
        r"""nv save""",
        r"""reboot""",
    ])
    JOB.log("切换卡槽成功，设备重启中", "ok")

def t_enable_adb(params):
    """走真机官方后台完整链路：登录 → 开发者选项 → 切 DEBUG 端口模式。
    2026-12-08 实测确认：设备固件自身会拒绝 DEVICE_MODE_SET（连官方后台点保存也失败），
    此时如实报错，不再假成功。"""
    ip = _check_ip(params.get("ip"), "192.168.0.1")
    pwd = (params.get("password") or "admin").strip()
    s = ZteWebSession(ip, log=lambda m, k="info": JOB.log(m, k))

    ok, msg = s.login(pwd)
    if not ok:
        raise RuntimeError(msg)

    ok, msg = s.developer_login(pwd)
    if not ok:
        raise RuntimeError(msg)

    cur = s.port_mode()
    JOB.log("当前端口模式：%s" % cur)
    if cur == "DEBUG":
        JOB.log("设备报告已是 DEBUG 模式；请检查 adb devices 或 USB 枚举是否出现调试接口", "ok")
        return

    ok, body = s.set_port_mode("DEBUG")
    if not ok:
        raise RuntimeError("设备拒绝切换调试模式（%s）。实测该机型官方后台点「调试模式」同样返回 failure，"
                           "属设备固件限制，非工具箱问题；可尝试先切回正常模式再切调试，或短接进 Bootrom 线刷。" % body[:120])
    JOB.log("✔ 调试模式指令已接受；请确认 adb devices 是否出现", "ok")

def t_enable_adb_f30b(params=None):
    require_device()
    sh("mount -o remount,rw /")
    sh("rm -rf /etc_ro/web/tcpdump.pcap")
    webbrowser.open("http://192.168.0.1/index.html#telnetd")
    JOB.log("已打开后台页面；需手动登录开启 USB 调试后重启设备，未自动下发任何指令", "step")

def t_backup_web(params=None):
    require_device()
    os.makedirs(BACKUP, exist_ok=True)
    sh("mount -o remount,rw /")
    sh("rm -rf /etc_ro/web/tcpdump.pcap")
    JOB.log("$ adb pull /etc_ro/web.zip -> backup/", "cmd")
    _adb(["pull", "/etc_ro/web.zip", BACKUP], timeout=600)
    JOB.log("$ adb pull /etc_ro/web -> backup/", "cmd")
    _adb(["pull", "/etc_ro/web", BACKUP], timeout=600)
    JOB.log("备份完成，存放于：%s" % BACKUP, "ok")

def t_flash_web(params=None):
    require_device()
    src = os.path.join(ZTE, "web.zip")
    if not os.path.isfile(src):
        raise RuntimeError("未找到 web.zip（ZTEWIFI 目录）")
    sh("mount -o remount,rw /")
    sh("rm /etc_ro/web -rf")
    sh("rm /etc_ro/web.zip -rf")
    push(src, "/etc_ro/")
    JOB.log("刷入完成，重启设备后生效", "ok")

def t_tiny_on(params):
    require_device()
    ip = _check_ip(params.get("ip"))
    if not ip:
        raise RuntimeError("百度直连免流 IP 不能为空")
    tiny_dir = os.path.join(ZTE, "tiny")
    if not os.path.isdir(tiny_dir):
        raise RuntimeError("未找到 tiny 目录（ZTEWIFI）")
    sh("mount -o remount,rw /")
    push(tiny_dir, "/var/")
    sh("chmod 777 /var/tiny -R")
    seq([
        r"""echo 'sleep 10' >> /etc/rc""",
        r"""echo '/var/tiny/start.sh' >> /etc/rc""",
        r"""echo '/var/tiny/stop.sh' >> /etc/rc""",
        r"""echo '/var/tiny/start.sh' >> /etc/rc""",
    ])
    JOB.log("· 写入百度直连 IP：%s" % ip, "step")
    seq([
        r"""sed -i 's#http_ip=180.101.50.208#http_ip=%s#g' /var/tiny/tiny.conf""" % ip,
        r"""sed -i 's#https_ip=180.101.50.208#https_ip=%s#g' /var/tiny/tiny.conf""" % ip,
        r"""reboot""",
    ])
    JOB.log("Tiny 脚本已刷入并自启，重启后生效", "ok")

def t_tiny_off(params=None):
    require_device()
    sh("mount -o remount,rw /")
    sh("rm /var/tiny -rf")
    seq([
        r"""sed -i '/tiny/d' /etc/rc""",
        r"""sed -i '/sleep 10/d' /etc/rc""",
        r"""reboot""",
    ])
    JOB.log("Tiny 脚本已删除，重启后生效", "ok")

# ---------------- Fastboot（高通/安卓线刷侧） ----------------
def t_fastboot(params=None):
    args = ((params or {}).get("args") or "").strip()
    if not args:
        raise RuntimeError("请输入 fastboot 命令参数（如 devices 或 -S 30M flash system system.img）")
    if not os.path.isfile(FASTBOOT):
        raise RuntimeError("未找到 fastboot.exe（%s）" % FASTBOOT)
    parts = args.split()
    JOB.log("$ fastboot " + args, "cmd")
    try:
        p = subprocess.run([FASTBOOT] + parts, capture_output=True, timeout=900,
                           errors="replace", creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise RuntimeError("fastboot 命令超时（900s），可能是镜像刷写中途中断")
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    for ln in out.splitlines():
        if ln.strip():
            JOB.log(ln, "ok" if p.returncode == 0 else "err")
    if p.returncode != 0:
        raise RuntimeError("fastboot 返回码 %d（设备不在 fastboot 模式或命令失败）" % p.returncode)
    JOB.log("✔ fastboot 完成", "ok")

# ---- 刷机研究长任务 ----
def t_root_adbd(params=None):
    flashkit.root_push_adbd(JOB.log, (params.get("ip") or "192.168.0.1").strip())

def t_root_card(params=None):
    ip = (params.get("ip") or "192.168.0.1").strip()
    n = int(params.get("n") or 1)
    flashkit.root_switch_card(JOB.log, ip, n)

def t_bootrom_flash(params=None):
    fw_path = (params.get("fw_path") or "").strip()
    flashkit.bootrom_flash(JOB.log, fw_path if fw_path else None,
                           exploit=bool(params.get("exploit")),
                           stock=bool(params.get("stock")))

def t_dl_probe(params=None):
    dlrescue.scan(JOB.log)

def t_dl_bringup(params=None):
    dlrescue.bringup(JOB.log, wait_s=int(params.get("wait_s") or 180))

def t_dl_flash(params=None):
    fw_path = (params.get("fw_path") or "").strip() or None
    raw = (params.get("parts") or "").strip()
    parts = [x.strip() for x in raw.split(",") if x.strip()] or None  # 空 = 安全集
    dlrescue.flash_image(JOB.log, fw_path, parts=parts,
                         host=(params.get("host") or "").strip() or None,
                         verify=bool(params.get("verify", True)))

def t_dl_backup(params=None):
    raw = (params.get("parts") or "").strip()
    if raw and raw.lower() != "all":
        parts = [x.strip() for x in raw.split(",") if x.strip()]
    else:
        parts = None  # all = 10 分区全备份
    dlrescue.backup_all(JOB.log, parts=parts,
                        host=(params.get("host") or "").strip() or None)

def t_dl_reboot(params=None):
    dlrescue.reboot(JOB.log, host=(params.get("host") or "").strip() or None)

# ---- 便携版一条龙 + 离线自检（网页端三步走） ----

def _run_offline_script(script):
    """以干净环境跑离线自检脚本，输出逐行实时流入网页日志（-u 关闭子进程缓冲）。"""
    exe = os.path.join(BASE, "runtime", "python.exe")
    env = dict(os.environ)
    env.pop("PYTHONIOENCODING", None)
    env["PYTHONUTF8"] = "0"
    p = subprocess.Popen([exe, "-u", os.path.join(BASE, script)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         env=env, cwd=BASE)
    for raw in iter(p.stdout.readline, b""):
        line = raw.decode("gbk", "replace").rstrip("\r\n")
        if line.strip():
            JOB.log(line)
    p.wait(timeout=120)
    JOB.log("%s 结束，退出码 %d%s" % (script, p.returncode,
            "（全绿通过）" if p.returncode == 0 else "（存在失败项，先解决再刷机）"),
            "ok" if p.returncode == 0 else "err")


def t_diag(params=None):
    _run_offline_script("诊断.py")


# 两套内置定稿固件：key -> (界面名称, 文件名, MD5 前缀)
BUILTIN_FWS = {
    "sms":  ("带短信屏显（MOD 完整版）",     "U10SPro_BogeNet_MOD_full.bin",  "7a7e6635"),
    "lite": ("不带短信屏显（简化去控开ADB）", "U10SPro_Lite_NoSMS_full.bin",   "f51afbf8"),
}

def _builtin_fw(key):
    name = (BUILTIN_FWS.get(key) or BUILTIN_FWS["sms"])[1]
    return os.path.join(BASE, "assets", "dl", name)


def t_dl_onekey(params=None):
    """第3步一条龙：接机 → 备份(强制) → 校验 → 刷 safe6 → 重启。已有完整备份自动跳过备份。"""
    JOB.say("act", "准备中：正在校验固件完整性，请稍候…")
    JOB.log("合规声明：本次刷写仅限自有设备的合法维护用途。严禁用于设备克隆、"
            "猫池/群控、非法入网、电信诈骗等违法活动，违者责任自负（详见 LICENSE.txt）。", "warn")
    fw_key = (params.get("fw") or "sms").strip()
    label, _, _md5pfx = BUILTIN_FWS.get(fw_key) or BUILTIN_FWS["sms"]
    fw_path = (params.get("fw_path") or "").strip() or None
    fw = fw_path or _builtin_fw(fw_key)
    if not os.path.isfile(fw):
        JOB.log("找不到固件：%s" % fw, "err")
        return
    h = hashlib.md5()
    with open(fw, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    dg = h.hexdigest()
    ok_prefixes = tuple(v[2] for v in BUILTIN_FWS.values())
    if fw_path:
        # 外部指定固件：必须匹配任一定稿版
        hit = dg.startswith(ok_prefixes)
        JOB.log("固件 %s  MD5=%s" % (os.path.basename(fw), dg), "ok" if hit else "err")
        if not hit:
            JOB.log("固件 MD5 与任一定稿版不符，拒绝刷入", "err")
            return
    else:
        JOB.log("固件选择：%s" % label, "step")
        JOB.log("固件 %s  MD5=%s" % (os.path.basename(fw), dg), "ok")

    out = dlrescue.FW_OUT
    bins = len([x for x in os.listdir(out) if x.endswith(".bin")]) if os.path.isdir(out) else 0

    # 第一步永远是确认刷写通道（快速探测约 3 秒）：设备不在 Web Failsafe → 立即提示短接并常驻等待
    JOB.say("act", "正在探测刷写通道…（约 3 秒；设备未在刷写模式会立即提示短接操作）")
    st = dlrescue.scan(JOB.log, fast=True)
    if not st["webfs"]:
        JOB.log("设备不在 Web Failsafe 模式 → 接机自举（Bootrom 握手，只写 RAM 不写 Flash）", "step")
        JOB.say("act", "请让设备【断电 → 短接 BOOT 触点 → 保持短接插 USB】，其余全自动")
        dlrescue.bringup(JOB.log, wait_s=600)
        st = dlrescue.scan(JOB.log, fast=True)
        if not st["webfs"]:
            JOB.log("Web Failsafe 未就绪——请重跑本任务", "err")
            JOB.say("err", "接机未成功（设备可能没抓到）。确认短接位置与插线时机后，直接点「开始」重试即可。")
            return
    JOB.log("★ Web Failsafe 就绪，刷写通道打开", "ok")

    # 备份闸门：无完整备份则强制备份；已有完整备份自动跳过
    if bins >= 10:
        JOB.log("已有完整备份（%d/10 bin）→ 备份阶段自动跳过，直接刷写" % bins, "ok")
        JOB.say("act", "备份完整，自动跳过 → 进入刷写（擦除→写入→回读校验，约几分钟）…")
    else:
        JOB.say("act", "备份中：10 个分区依次读取保存，全程勿拔线、勿断电")
        JOB.log("开始全分区备份（10 分区，含 IMEI/校准）...", "step")
        dlrescue.backup_all(JOB.log)
        bins = len([x for x in os.listdir(out) if x.endswith(".bin")]) if os.path.isdir(out) else 0
        if bins < 10:
            JOB.log("备份不完整（%d/10），已终止刷入——重跑本任务即可续传" % bins, "err")
            JOB.say("err", "备份没做完就中断了（%d/10）。别慌：设备没坏，直接点「开始」重跑，已备份的分区自动跳过。" % bins)
            return
        JOB.log("备份完整：%d/10 个 .bin（fw_out）" % bins, "ok")

    JOB.say("act", "刷写中：擦除 → 写入 → 回读校验，全程勿拔线、勿断电（约几分钟）")
    JOB.log("开始刷写 safe 6 分区（保 IMEI/校准）+ 逐分区回读校验 ...", "step")
    try:
        dlrescue.flash_image(JOB.log, fw, parts=dlrescue.SAFE_PARTS, verify=True,
                             ctx={"工具版本": APP_VER, "固件": os.path.basename(fw)})
    except RuntimeError as e:
        if "坏块" in str(e):
            JOB.say("err", "写入校验连续 3 次未过，疑似 NAND 坏块。坏块分析报告已生成在 app\\fw_out 目录——"
                           "把该报告文件发给协助者即可快速定位。设备未损坏、可随时用备份回刷救援。")
        raise
    JOB.say("act", "刷写与回读校验全部通过 → 正在发送重启命令…")
    dlrescue.reboot(JOB.log)
    JOB.say("ok", "✔ 全部完成！约 1 分钟后设备 WiFi 灯亮起即可正常使用（拔下停 3 秒再插=冷启动）")

TASKS = {
    "unlock_hidden":    (t_unlock_hidden, "开启隐藏功能"),
    "install_atweb":    (t_install_atweb, "安装 ATWeb 高级后台"),
    "decontrol":        (t_decontrol, "通用普通去控"),
    "enable_sms":       (t_enable_sms, "开启短信功能"),
    "reboot":           (t_reboot, "重启设备"),
    "fix_keypad":       (t_fix_keypad, "修复屏幕按键失灵"),
    "sms_forward_on":   (t_sms_forward_on, "开启短信转发"),
    "sms_forward_off":  (t_sms_forward_off, "关闭短信转发"),
    "switch_sim":       (t_switch_sim, "强制切换外置卡"),
    "enable_adb":       (t_enable_adb, "开启 ADB 调试模式"),
    "enable_adb_f30b":  (t_enable_adb_f30b, "开启 ADB（F30B PRO）"),
    "backup_web":       (t_backup_web, "备份 web 后台"),
    "flash_web":        (t_flash_web, "刷入全功能后台"),
    "tiny_on":          (t_tiny_on, "开启 Tiny 免流"),
    "tiny_off":         (t_tiny_off, "关闭 Tiny 免流"),
    "root_adbd":        (t_root_adbd, "解锁 ADB（Root 注入）"),
    "root_card":        (t_root_card, "SIM 卡槽切换（Root 链）"),
    "bootrom_flash":    (t_bootrom_flash, "Bootrom 载入 stage1/stage2"),
    "dl_probe":         (t_dl_probe, "DL 救砖 · 通道探测"),
    "dl_bringup":       (t_dl_bringup, "DL 救砖 · Bootrom 自举进 U-Boot（Web Failsafe）"),
    "dl_flash":         (t_dl_flash, "DL 救砖 · Web Failsafe 刷写分区"),
    "dl_backup":        (t_dl_backup, "DL 救砖 · Web Failsafe 备份分区"),
    "dl_reboot":        (t_dl_reboot, "DL 救砖 · 发送设备重启"),
    "diag":             (t_diag, "排查诊断（包完整性 + 本机环境）"),
    "dl_onekey":        (t_dl_onekey, "一键 · DL 备份并刷固件（一条龙）"),
    "fastboot":         (t_fastboot, "Fastboot 命令（高通/安卓线刷）"),
}

# ---------------- 外部工具启动 ----------------
def list_cpe_cmds():
    """枚举 cpetools-exploration 下的 .cmd 启动器，自动分组"""
    ufi, util = [], []
    if os.path.isdir(CPE):
        for name in sorted(os.listdir(CPE)):
            if name.lower().endswith(".cmd"):
                clean = name[:-4].strip()
                item = {"file": name, "label": clean}
                if "ufiTool" in clean:
                    item["label"] = clean.split("ufiTool-", 1)[-1].strip()
                    ufi.append(item)
                else:
                    util.append(item)
    return {"ufi": ufi, "util": util}

# 随身WiFi助手 5.1 工具集（相对 SWA 路径，启动时以各自目录为工作目录）
SWA_TOOLS = [
    ("随身WiFi助手.bat",              "随身WiFi助手 5.1 主程序", "📱",
     "原版全功能菜单：ADB/fastboot/9008 三模式自动识别，几百项刷机改串功能", "主程序"),
    ("file/miko/adb/miko1.exe",       "miko 9008", "🧱",
     "高通 9008 刷机平台，救砖利器（配合 9008 驱动）", "9008"),
    ("file/QualcommPremiumTool/9008tool.exe", "9008Tool", "🧱",
     "Qualcomm Premium Tool，9008 模式读写/修复", "9008"),
    ("file/miflash/miflash.exe",      "MiFlash 线刷", "🧱",
     "小米官方线刷工具，支持 9008 深度刷机", "9008"),
    ("file/XH/XH.exe",                "XH 高通工具", "⚡",
     "XH 综合工具箱（自带独立 adb/fastboot）", "高通"),
    ("file/CH341A/CH341A.exe",        "CH341A 编程器", "🔌",
     "SPI Flash 编程器，拆机读写存储芯片的最后手段", "硬件"),
    ("file/ARDC/ARDC.exe",            "ARDC 投屏", "🖥️",
     "安卓设备投屏与鼠标键盘控制", "投屏"),
    ("file/FlySee/FlySee.exe",        "FlySee", "🖥️",
     "设备信息查看工具", "查看"),
    ("file/Todesk/todesk.exe",        "ToDesk", "🌐",
     "远程协助（远程帮刷场景）", "远程"),
    ("file/drive/drive.exe",          "通用驱动安装器", "🛠️",
     "一键安装 ADB / 9008 等驱动", "驱动"),
    ("file/ZXIC/ZTEDrvSetup.exe",     "中兴官方驱动", "🛠️",
     "ZTEDrvSetup 中兴设备驱动", "驱动"),
    ("file/ZXIC/改串工具.exe",         "ZXIC 改串工具", "🔧",
     "中兴微 IMEI/串号修改", "ZXIC"),
    ("file/ZXIC/zxic1869.exe",        "zxic1869", "🔧",
     "中兴微 1869 平台工具", "ZXIC"),
]

def list_swa():
    out = []
    for rel, label, ico, desc, tag in SWA_TOOLS:
        out.append({"file": rel.replace("\\", "/"), "label": label,
                    "ico": ico, "desc": desc, "tag": tag,
                    "ok": os.path.isfile(os.path.join(SWA, rel))})
    return out

# MF936 F32Pro 一键刷机工具（deps/MF936刷机工具，启动时以工具目录为工作目录）
MF936_TOOLS = [
    ("1_一键刷入F32Pro.bat",  "一键刷入 F32Pro", "🚀",
     "刷入 F32Pro 高级后台（美化界面+AT控制台+短信转发），自动校验/备份/重启，仅写后台文件不碰 IMEI", "刷入"),
    ("2_一键恢复原厂.bat",    "一键恢复原厂", "↩️",
     "彻底删除刷入内容回到原厂后台，不依赖 80 后台，adb 能连即可救回", "恢复"),
    ("使用说明.txt",          "使用说明", "📖",
     "v3.2 修正版说明：适用机型、安全保证、目录结构、注意事项", "说明"),
    ("变更清单.txt",          "变更清单", "📋",
     "相对原版 V2 包的全部差异说明", "说明"),
]

def list_mf936():
    out = []
    for rel, label, ico, desc, tag in MF936_TOOLS:
        out.append({"file": rel.replace("\\", "/"), "label": label,
                    "ico": ico, "desc": desc, "tag": tag,
                    "ok": os.path.isfile(os.path.join(MF936, rel))})
    return out

def zte_unlock_password(imei6):
    """ZTE 设备解锁密码：IMEI 最后 6 位按权重 2~7 逐位乘后取模 10（sub_126C 算法）"""
    imei6 = (imei6 or "").strip()
    if not _re.match(r"^\d{6}$", imei6):
        raise RuntimeError("请输入有效的 6 位数字（IMEI 最后 6 位）")
    weights = [2, 3, 4, 5, 6, 7]
    chars = [""] * 6
    for i in range(5, -1, -1):
        product = int(imei6[5 - i]) * weights[5 - i]
        chars[i] = str(product % 10)
    return "".join(chars)

def fastboot_devices():
    """fastboot devices 输出（高通/安卓侧线刷模式）"""
    if not os.path.isfile(FASTBOOT):
        return []
    try:
        p = subprocess.run([FASTBOOT, "devices"], capture_output=True,
                           timeout=10, errors="replace", creationflags=NO_WINDOW)
        out = []
        for ln in (p.stdout or "").splitlines():
            ln = ln.strip()
            if ln and "\t" in ln:
                serial, state = ln.split("\t", 1)
                out.append({"serial": serial, "state": state.strip()})
        return out
    except Exception:
        return []

def qd9008_ports():
    """高通 9008 下载模式端口（Qualcomm/Quectel QDLoader）"""
    try:
        import serial.tools.list_ports
        out = []
        for p in serial.tools.list_ports.comports():
            desc = (p.description or "")
            hwid = (p.hwid or "")
            if "9008" in desc or "QDLoader" in desc or \
               "VID:PID=05C6:9008" in hwid.upper():
                out.append({"port": p.device, "desc": desc})
        return out
    except Exception:
        return []

def resource_check():
    checks = [
        ("ADB 主程序",      os.path.isfile(ADB)),
        ("ATWeb 程序",      os.path.isfile(os.path.join(ZTE, "atweb"))),
        ("菜单 menu.js",    os.path.isfile(os.path.join(ZTE, "menu.js"))),
        ("去控 rm_dev.sh",  os.path.isfile(os.path.join(ZTE, "rm_dev.sh"))),
        ("短信转发组件",    os.path.isfile(os.path.join(ZTE, "strace")) and os.path.isfile(os.path.join(ZTE, "alice-pusher-bot"))),
        ("Tiny 免流目录",   os.path.isdir(os.path.join(ZTE, "tiny")) and os.path.isfile(os.path.join(ZTE, "tiny", "start.sh"))),
        ("全功能后台包",    os.path.isfile(os.path.join(ZTE, "web.zip"))),
        ("ufiTool 工具集",  os.path.isfile(os.path.join(CPE_BIN, "lua54.exe"))),
        ("企鹅WIFI助手",    os.path.isfile(os.path.join(PENGUIN, "home.exe"))),
        ("fastboot 程序",   os.path.isfile(FASTBOOT)),
        ("随身WiFi助手主程序", os.path.isfile(os.path.join(SWA, "随身WiFi助手.bat"))),
        ("miko 9008",       os.path.isfile(os.path.join(SWA, "file", "miko", "adb", "miko1.exe"))),
        ("CH341A 编程器",   os.path.isfile(os.path.join(SWA, "file", "CH341A", "CH341A.exe"))),
        ("MF936 刷机工具",  os.path.isfile(os.path.join(MF936, "1_一键刷入F32Pro.bat"))),
        ("SIM 解锁计算器",  os.path.isfile(os.path.join(UNLOCK_DIR, "zte_unlock_password.html"))),
    ]
    return [{"name": n, "ok": bool(v)} for n, v in checks]

def launch(kind, arg=None):
    import ctypes
    def _shell_open(path, cwd):
        """ShellExecuteW 打开 .cmd/.bat：Unicode 文件名安全。
        坑（2026-12-08 实测）：启动器文件名带 emoji/特殊符号前缀（🔧⊙▣★）时，
        `cmd /c start` 在 GBK 代码页下解析不了文件名，静默失败无任何窗口；
        Explorer 双击等价的 ShellExecuteW 则完全正常，且可指定工作目录。"""
        rc = ctypes.windll.shell32.ShellExecuteW(None, "open", path, None, cwd, 1)
        if int(rc) <= 32:
            raise RuntimeError("启动失败（ShellExecute code=%s）：%s" % (rc, path))
    def _launch_exe(path, cwd):
        """exe 直启：完整路径；带管理员 manifest 的报 WinError 740 时走 runas 提权"""
        try:
            subprocess.Popen([path], cwd=cwd, creationflags=CREATE_NEW_CONSOLE)
        except OSError as e:
            if os.name == "nt" and getattr(e, "winerror", None) == 740:
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", path, None, cwd, 1)
                if int(rc) <= 32:
                    raise RuntimeError("提权启动失败（UAC 被拒或系统拒绝，code=%s）" % rc)
            else:
                raise
    if kind == "cmd" and arg:
        path = os.path.join(CPE, arg)
        if not os.path.isfile(path):
            raise RuntimeError("启动器不存在：%s" % arg)
        _shell_open(path, CPE)
    elif kind == "punguin":
        exe = os.path.join(PENGUIN, "home.exe")
        if not os.path.isfile(exe):
            raise RuntimeError("未找到企鹅WIFI助手（%s）" % exe)
        _launch_exe(exe, PENGUIN)
    elif kind == "swa" and arg:
        arg = arg.replace("/", "\\")
        path = os.path.join(SWA, arg)
        if not os.path.isfile(path):
            raise RuntimeError("随身WiFi助手组件不存在：%s" % arg)
        cwd = os.path.dirname(path)
        if arg.lower().endswith(".bat"):
            _shell_open(path, cwd)
        else:
            _launch_exe(path, cwd)
    elif kind == "mf936" and arg:
        arg = arg.replace("/", "\\")
        path = os.path.join(MF936, arg)
        if not os.path.isfile(path):
            raise RuntimeError("MF936 工具不存在：%s" % arg)
        if arg.lower().endswith(".bat"):
            _shell_open(path, MF936)
        else:
            os.startfile(path)  # 说明文档用系统默认程序打开
    elif kind == "unlockpage":
        page = os.path.join(UNLOCK_DIR, "zte_unlock_password.html")
        if not os.path.isfile(page):
            raise RuntimeError("未找到解锁计算器页面")
        os.startfile(page)
    elif kind == "adbshell":
        subprocess.Popen('start "ADB Shell" cmd /k ""%s" shell"' % ADB,
                         cwd=ZTE, shell=True, creationflags=CREATE_NEW_CONSOLE)
    elif kind == "u10spro" and arg:
        arg = arg.replace("/", "\\")
        path = os.path.join(U10SPRO, arg)
        if not os.path.isfile(path):
            raise RuntimeError("U10S Pro 工具不存在：%s" % arg)
        if arg.lower().endswith(".bat"):
            _shell_open(path, U10SPRO)
        else:
            os.startfile(path)  # 说明文档用系统默认程序打开
    else:
        raise RuntimeError("未知启动类型")

# ---------------- 升级通道（V2.2 增补：Gitee manifest + 增量补丁包） ----------------
APP_DIR   = os.path.dirname(os.path.abspath(__file__))
UPDATE_CFG_FILE = os.path.join(APP_DIR, "update.json")
UPDATE_CACHE = {"t": 0.0, "data": None}

def _update_cfg():
    try:
        with open(UPDATE_CFG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}

def _ver_tuple(v):
    """'2.2-enhanced' -> (2, 2)；解析失败返回 (0, 0)"""
    m = _re.match(r"(\d+)\.(\d+)", str(v or ""))
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)

_RAW_URL_RE = _re.compile(r"https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)")

def _url_mirrors(url):
    """raw.githubusercontent.com 在部分网络被 DNS 污染（解析到 0.0.0.0），
    返回依次尝试的镜像序列：raw 原址 → jsDelivr CDN（同源 GitHub 文件）。
    镜像内容最终由 manifest 中的 MD5 校验兜底，不引入额外信任。"""
    url = (url or "").strip()
    m = _RAW_URL_RE.match(url)
    if not m:
        return [url]
    user, repo, branch, path = m.groups()
    return [url,
            "https://cdn.jsdelivr.net/gh/%s/%s@%s/%s" % (user, repo, branch, path)]

def _purge_jsdelivr(url):
    """jsDelivr 对 @main 分支有最长 ~12h 缓存：raw 失败走镜像前，先请求
    purge.jsdelivr.net 强刷该文件缓存（失败忽略，不影响主流程）。"""
    m = _RAW_URL_RE.match((url or "").strip())
    if not m:
        return
    try:
        user, repo, branch, path = m.groups()
        pur = "https://purge.jsdelivr.net/gh/%s/%s@%s/%s" % (user, repo, branch, path)
        req = urllib.request.Request(pur, headers={"User-Agent": "ZTEW-Toolbox-Updater/" + APP_VER})
        urllib.request.urlopen(req, timeout=6).read(64)
    except Exception:
        pass

def update_check(force=False):
    """拉取更新清单并比对版本；清单格式见 docs/update-manifest-template.json"""
    cfg = _update_cfg()
    url = (cfg.get("manifest_url") or "").strip()
    if not url:
        return {"ok": False, "configured": False,
                "error": "未配置更新源：请编辑工具箱根目录 update.json，填入 GitHub 仓库 raw 的 manifest.json 地址"}
    now = time.time()
    if not force and UPDATE_CACHE["data"] is not None and now - UPDATE_CACHE["t"] < 300:
        return UPDATE_CACHE["data"]
    man, last_err = None, None
    for u in _url_mirrors(url):
        if "cdn.jsdelivr.net" in u:
            _purge_jsdelivr(url)
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "ZTEW-Toolbox-Updater/" + APP_VER})
            with urllib.request.urlopen(req, timeout=10) as r:
                man = json.loads(r.read().decode("utf-8", "replace"))
            break
        except Exception as e:
            last_err = e
    if man is None:
        data = {"ok": False, "configured": True,
                "error": "获取更新清单失败：%s（raw 与镜像均已尝试）" % last_err}
        UPDATE_CACHE.update(t=now, data=data)
        return data
    latest = str(man.get("version", ""))
    data = {"ok": True, "configured": True,
            "current": APP_VER, "latest": latest,
            "date": man.get("date", ""), "notes": man.get("notes", ""),
            "package": man.get("package") or {},
            "has_update": _ver_tuple(latest) > _ver_tuple(APP_VER)}
    UPDATE_CACHE.update(t=now, data=data)
    return data

def _download(url, dst, expect_md5=""):
    """依次尝试 raw / 镜像下载；只有 MD5 校验通过才算成功，全程不落脏数据。"""
    last_err = None
    for u in _url_mirrors(url):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "ZTEW-Toolbox-Updater/" + APP_VER})
            h = hashlib.md5()
            got = 0
            with urllib.request.urlopen(req, timeout=60) as r, open(dst, "wb") as f:
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
            real = h.hexdigest()
            if expect_md5 and real.lower() != expect_md5.lower():
                last_err = RuntimeError("镜像 %s 内容 MD5 不符（期望 %s，实际 %s）" % (u, expect_md5[:8] + "…", real[:8] + "…"))
                continue
            return got, real
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("补丁包下载失败：%s" % url)

def update_apply():
    """检查→下载→MD5 校验→路径安检→备份→解包→自动重启。任一步失败都不落盘。"""
    chk = update_check(force=True)
    if not chk.get("ok"):
        return False, chk.get("error", "检查更新失败")
    if not chk.get("has_update"):
        return False, "当前已是最新版本 %s" % APP_VER
    pkg = chk.get("package") or {}
    url, md5 = (pkg.get("url") or "").strip(), (pkg.get("md5") or "").strip()
    if not url:
        return False, "更新清单缺少补丁包地址（package.url）"
    tmp_zip = os.path.join(tempfile.gettempdir(), "ztbx_update_%d.zip" % int(time.time()))
    bdir = None
    try:
        JOB.log("升级通道：下载补丁包 …")
        size, real = _download(url, tmp_zip, md5)
        JOB.log("升级通道：下载完成 %.1f KB，MD5 %s…" % (size / 1024.0, real[:8]))
        with zipfile.ZipFile(tmp_zip) as z:
            names = []
            for n in z.namelist():
                nn = n.replace("\\", "/")
                if nn.startswith("/") or ":" in nn or ".." in nn.split("/"):
                    raise RuntimeError("补丁包包含非法路径：%s（已拒绝）" % n)
                if nn.endswith("/"):
                    continue
                names.append(nn)
            if not names:
                raise RuntimeError("补丁包为空")
            if "supertool.py" in names:
                JOB.log("升级通道：本次更新包含主程序，升级后服务将自动重启")
            # 逐文件备份（可回滚）
            bdir = os.path.join(APP_DIR, "backup", "preupdate-" + time.strftime("%Y%m%d-%H%M%S"))
            for n in names:
                dst = os.path.join(APP_DIR, n.replace("/", os.sep))
                if os.path.isfile(dst):
                    bdst = os.path.join(bdir, n.replace("/", os.sep))
                    os.makedirs(os.path.dirname(bdst), exist_ok=True)
                    shutil.copy2(dst, bdst)
            for n in names:
                dst = os.path.join(APP_DIR, n.replace("/", os.sep))
                os.makedirs(os.path.dirname(dst) or APP_DIR, exist_ok=True)
                with z.open(n) as src, open(dst, "wb") as f:
                    shutil.copyfileobj(src, f)
        try:
            os.remove(tmp_zip)
        except Exception:
            pass
        JOB.log("升级通道：补丁已应用（%d 个文件），原文件备份于 backup\\%s"
                % (len(names), os.path.basename(bdir)), "ok")
        return True, "已升级并备份，服务即将自动重启"
    except Exception as e:
        try:
            os.remove(tmp_zip)
        except Exception:
            pass
        return False, "升级失败（未修改任何文件）：%s" % e

_RESTARTING = False

def _restart_self():
    """延迟约 2 秒：结束当前进程并以原方式拉起新实例（detached，无窗口）。
    用 ping 做延时——timeout 在无控制台会话会报错；护栏防重复链叠加出多实例。"""
    global _RESTARTING
    if _RESTARTING:
        return
    _RESTARTING = True
    pid = os.getpid()
    py = sys.executable
    script = os.path.join(APP_DIR, "supertool.py")
    cmd = ('ping -n 3 127.0.0.1 >nul & taskkill /F /PID %d >nul 2>&1 '
           '& start "" /D "%s" "%s" "%s"' % (pid, APP_DIR, py, script))
    DETACHED = 0x00000008 | 0x08000000   # DETACHED_PROCESS | CREATE_NO_WINDOW
    subprocess.Popen(["cmd", "/c", cmd], cwd=APP_DIR,
                     creationflags=DETACHED, close_fds=True)

def t_update_apply(params):
    ok, msg = update_apply()
    if ok:
        JOB.log("升级通道：%s" % msg, "ok")
        JOB.log("服务 2 秒后自动重启，页面请稍候刷新…", "warn")
        _restart_self()
        return msg
    raise RuntimeError(msg)

TASKS["update_apply"] = (t_update_apply, "应用更新（升级通道）")   # 定义在升级通道段，此处后置注册

# ---------------- ZTE-jffs2 固件解包浏览器（自研解析器，零第三方依赖） ----------------
# 解析器本体在 fwtools/（fwextract.py + fwjffs2.py + lzo1x.py），此处做 Web 封装：
#   扫描分区 -> 浏览文件树 -> 预览/导出文件，纯本地解析不接触设备。
_fwtools_dir = os.path.join(BASE, "fwtools")
if os.path.isdir(_fwtools_dir) and _fwtools_dir not in sys.path:
    sys.path.insert(0, _fwtools_dir)

# 已逆向的 U10S Pro 128MB 编程器镜像分区表（off/size 按镜像绝对偏移）
ZFS_PARTS = [
    ("zloader",    0x0000000, 0x020000),
    ("uboot",      0x0020000, 0x100000),
    ("uboot-mirr", 0x0120000, 0x100000),
    ("nvrofs",     0x0220000, 0x200000),
    ("imagefs",    0x0420000, 0x800000),
    ("rootfs",     0x0C20000, 0x3000000),
    ("resource",   0x3C20000, 0x800000),
    ("userdata",   0x4420000, 0x1800000),
    ("yaffs",      0x5C20000, 0x200000),
    ("zterw",      0x5E20000, 0x2100000),
]

ZFS_CACHE = {}            # (abspath, off, ln) -> 解析结果，最多留 3 个分区
ZFS_CACHE_ORDER = []

def _zfs_parsed(path, off, ln):
    import fwextract as FX
    key = (os.path.abspath(path), off, ln)
    if key in ZFS_CACHE:
        return ZFS_CACHE[key]
    data = FX.load_partition(path, off, ln)
    dirents, inodes, stat = FX.parse(data)
    tree = FX.build_tree(dirents)
    entries = FX.resolve(tree)
    # 每个文件的大小：取该 inode 最高 ver 分片的 isize
    isize_of = {}
    for ino, frags in inodes.items():
        best = max(frags, key=lambda f: f["ver"])
        isize_of[ino] = best["isize"]
    files = []   # [{path, dtype(4=目录/8=文件/10=软链), size}]
    by_path = {}
    for ino, dtype, p, mctime in entries:
        files.append({"path": p, "dtype": dtype,
                      "size": isize_of.get(ino, 0) if dtype != 4 else 0})
        by_path[p] = (ino, dtype)
    parsed = {"files": files, "inodes": inodes, "stat": dict(stat), "by_path": by_path}
    ZFS_CACHE[key] = parsed
    ZFS_CACHE_ORDER.append(key)
    while len(ZFS_CACHE_ORDER) > 3:
        old = ZFS_CACHE_ORDER.pop(0)
        ZFS_CACHE.pop(old, None)
    return parsed

def _zfs_kind(head):
    if head[:2] == b"\x85\x19":
        return "jffs2"          # ZTE 定制 jffs2（魔数与标准值互换的 u16 0x1985）
    if head[:4] == b"UBI\x00" or head[:4] == b"UBI#":
        return "ubi"
    if set(head) == {0xFF}:
        return "empty"
    return "other"

def zfs_scan(log, path):
    """扫描固件镜像全部已知分区：识别文件系统类型并解析 jffs2 分区统计。"""
    if not os.path.isfile(path):
        raise RuntimeError("文件不存在：%s" % path)
    fsize = os.path.getsize(path)
    log("载入 %s（%.1f MB），开始扫描 %d 个分区" %
        (os.path.basename(path), fsize / 1048576.0, len(ZFS_PARTS)))
    out = []
    import fwjffs2 as J
    with open(path, "rb") as f:
        for name, off, ln in ZFS_PARTS:
            if off >= fsize:
                continue
            f.seek(off)
            head = f.read(min(ln, 4096))
            kind = _zfs_kind(head)
            info = {"name": name, "off": off, "size": ln, "kind": kind,
                    "files": 0, "symlinks": 0, "dirs": 0, "errors": []}
            if kind == "jffs2":
                try:
                    parsed = _zfs_parsed(path, off, ln)
                    info["files"] = sum(1 for x in parsed["files"] if x["dtype"] == 8)
                    info["symlinks"] = sum(1 for x in parsed["files"] if x["dtype"] == 10)
                    info["dirs"] = sum(1 for x in parsed["files"] if x["dtype"] == 4)
                    info["nodes"] = parsed["stat"].get("dirent", 0) + parsed["stat"].get("inode", 0)
                    log("· %-9s off=0x%07X  jffs2  文件=%d 目录=%d 软链=%d" %
                        (name, off, info["files"], info["dirs"], info["symlinks"]), "ok")
                except Exception as e:
                    info["errors"] = [str(e)[:120]]
                    log("· %-9s off=0x%07X  jffs2 解析失败: %s" % (name, off, e), "err")
            else:
                log("· %-9s off=0x%07X  %s" % (name, off, kind))
            out.append(info)
    return {"ok": True, "file": path, "filesize": fsize, "parts": out}

def zfs_tree(path, off, ln):
    parsed = _zfs_parsed(path, off, ln)
    files = sorted(parsed["files"], key=lambda x: x["path"])
    return {"ok": True, "files": files, "stat": parsed["stat"]}

def zfs_file(log, path, off, ln, fp, want_b64=False):
    """读取分区中单个文件：文本直接预览（截断 64KB），二进制按需 base64/导出。"""
    import fwextract as FX
    parsed = _zfs_parsed(path, off, ln)
    hit = parsed["by_path"].get(fp)
    if hit is None:
        raise RuntimeError("文件不存在于该分区：%s" % fp)
    ino, dtype = hit
    if dtype == 4:
        raise RuntimeError("该路径是目录，请用浏览功能")
    frags = parsed["inodes"].get(ino)
    if not frags:
        raise RuntimeError("无 inode 数据节点")
    blob = FX.rebuild_file(frags)
    md5 = hashlib.md5(blob).hexdigest()
    log("读取 %s：%d 字节，md5=%s" % (fp, len(blob), md5[:8]))
    head = blob[:4096]
    is_text = b"\x00" not in head and len(head) > 0
    out = {"ok": True, "path": fp, "size": len(blob), "md5": md5, "is_text": is_text}
    if is_text:
        txt = blob[:65536].decode("utf-8", "replace")
        if len(blob) > 65536:
            txt += "\n…（已截断，共 %d 字节，可导出查看全文）" % len(blob)
        out["text"] = txt
    elif want_b64 and len(blob) <= 512 * 1024:
        import base64
        out["b64"] = base64.b64encode(blob).decode("ascii")
    else:
        out["hint"] = "二进制文件（%d 字节），请使用导出功能保存到本地" % len(blob)
    return out

def zfs_export(log, path, off, ln, fp):
    """把分区中的单个文件导出到 backup/fw_export/<分区名>/ 目录。"""
    import fwextract as FX
    parsed = _zfs_parsed(path, off, ln)
    hit = parsed["by_path"].get(fp)
    if hit is None:
        raise RuntimeError("文件不存在于该分区：%s" % fp)
    ino, dtype = hit
    if dtype == 4:
        raise RuntimeError("该路径是目录，请用浏览功能")
    frags = parsed["inodes"].get(ino)
    if not frags:
        raise RuntimeError("无 inode 数据节点")
    blob = FX.rebuild_file(frags)
    md5 = hashlib.md5(blob).hexdigest()
    part = next((p[0] for p in ZFS_PARTS if p[1] == off), "part%X" % off)
    dst = os.path.join(BASE, "backup", "fw_export", part, fp.lstrip("/").replace("/", os.sep))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "wb") as f:
        f.write(blob)
    log("已导出 %s（%d 字节）→ %s" % (fp, len(blob), dst), "ok")
    return {"ok": True, "path": dst, "size": len(blob), "md5": md5}

# ---------------- HTTP 服务 ----------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True  # 浏览器断连属正常噪音，静默

    def _send(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        # 允许从静态预览面板/file:// 等其它源访问 API（配合前端 APIBASE 自动回落）
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def do_GET(self):
        if self.path == "/":
            fp = os.path.join(UI_DIR, "index.html")
            with open(fp, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path in ("/guide", "/guide.html"):
            fp = os.path.join(UI_DIR, "guide.html")
            if not os.path.isfile(fp):
                self.send_error(404, "guide.html missing")
                return
            with open(fp, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/api/status":
            try:
                rc, out = _adb(["devices", "-l"], timeout=8)
                devices = []
                # 坑（2026-12-27 实测）：adb devices -l 新版输出是空格对齐，
                # 行内没有 \t，按 "\t" 切分永远解析出 0 台 → ADB 通道恒显示不可用
                for line in out.splitlines():
                    s = line.strip()
                    if not s or s.startswith("*") or s.startswith("List of"):
                        continue
                    parts = s.split()
                    if len(parts) < 2 or not parts[1].replace(":", ""):
                        continue
                    serial, state = parts[0], parts[1]
                    if state not in ("device", "offline", "unauthorized",
                                     "recovery", "sideload", "no permissions"):
                        continue
                    model = ""
                    for tok in parts[2:]:
                        if tok.startswith("model:"):
                            model = tok.split(":", 1)[1].replace("_", " ")
                    devices.append({"serial": serial, "state": state, "model": model})
            except Exception:
                devices = []
            det = detect_channels(devices)
            self._send({"devices": devices, "network": det["network"],
                        "usb": det["usb"], "channels": det["channels"],
                        "mode": det["mode"], "modeLabel": det["modeLabel"],
                        "advice": det["advice"],
                        "job": JOB.snapshot(),
                        "resources": resource_check(),
                        "cmds": dict(list_cpe_cmds(), swa=list_swa(), mf936=list_mf936())})
        elif self.path == "/api/serial/list":
            self._send({"ports": SER.list_ports(), "bauds": serialkit.BAUDS,
                        "status": SER.status(), "deps": serialkit.HAS_SERIAL})
        elif self.path == "/api/device/info":
            self._send({"ok": True, "info": device_info()})
        elif self.path == "/api/version":
            self._send({"ver": APP_VER, "pid": os.getpid(), "port": REAL_PORT})
        elif self.path == "/api/update/check":
            self._send(update_check())
        elif self.path == "/api/relay/config":
            cfg = _relay_cfg()
            self._send({"ok": True, "cfg": cfg, "lan_ip": _lan_ip(), "port": PORT})
        else:
            self._send({"error": "not found"}, 404)

    def do_POST(self):
        try:
            if self.path == "/api/version":
                return self._send({"ver": APP_VER, "pid": os.getpid(),
                                   "cwd": os.getcwd()})
            if self.path == "/api/shutdown":
                self._send({"ok": True})
                def _do_shutdown():
                    SHUTDOWN.set()
                    if SHUTDOWN_CB:
                        SHUTDOWN_CB()
                threading.Timer(0.3, _do_shutdown).start()
                return
            if self.path == "/api/run":
                body = self._body()
                task = body.get("task")
                if task not in TASKS:
                    return self._send({"ok": False, "error": "未知任务"}, 400)
                fn, name = TASKS[task]
                params = body.get("params") or {}
                started = JOB.start(name, lambda: fn(params))
                return self._send({"ok": started,
                                   "error": None if started else "已有任务在执行"})
            if self.path == "/api/launch":
                body = self._body()
                launch(body.get("kind"), body.get("arg"))
                return self._send({"ok": True})
            if self.path == "/api/open":
                body = self._body()
                webbrowser.open(body.get("url") or "http://192.168.0.1")
                return self._send({"ok": True})
            if self.path == "/api/clearlog":
                with JOB.lock:
                    JOB.lines = []
                return self._send({"ok": True})
            # ---- 短信转发 SMTP 中转（设备端 alice-pusher-bot 推到本端点） ----
            if self.path == "/relay/sms":
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    obj = json.loads(raw.decode("utf-8", "replace") or "{}")
                except Exception:
                    obj = {}
                content = _relay_extract_text(obj)
                if not content:
                    return self._send({"ok": False, "error": "no content"}, 400)
                cfg = _relay_cfg()
                if not cfg.get("host") or not cfg.get("to"):
                    return self._send({"ok": False, "error": "SMTP not configured"}, 500)
                # 立即应答设备，邮件后台发送（SMTP 全程可达 10s+，避免设备端等待超时）
                threading.Thread(target=_smtp_send, args=(cfg, content), daemon=True).start()
                return self._send({"ok": True})
            if self.path == "/api/relay/config":
                relay_save_config(self._body())
                return self._send({"ok": True})
            if self.path == "/api/relay/test":
                cfg = self._body() or {}
                if not cfg.get("host"):
                    cfg = _relay_cfg()
                if not cfg.get("host") or not cfg.get("to"):
                    return self._send({"ok": False, "error": "SMTP 未配置"}, 400)
                threading.Thread(target=_smtp_send,
                                 args=(cfg, "这是一封测试邮件：短信转发 SMTP 中转通道正常。"),
                                 daemon=True).start()
                return self._send({"ok": True, "msg": "测试邮件已提交发送"})
            # ---- SIM 解锁密码计算 ----
            if self.path == "/api/unlockpw":
                body = self._body()
                return self._send({"ok": True,
                                   "password": zte_unlock_password(body.get("imei6") or "")})
            # ---- 刷机研究 ----
            if self.path == "/api/usb/scan":
                r = flashkit.usb_scan(JOB.log)
                # 叠加高通侧检测：fastboot 设备 + 9008 端口（随身WiFi助手资产）
                r["fastboot"] = fastboot_devices()
                r["qd9008"] = qd9008_ports()
                if r.get("mode") == "无中兴设备" and (r["fastboot"] or r["qd9008"]):
                    r["mode"] = ("fastboot" if r["fastboot"] else "9008")
                return self._send(r)
            if self.path == "/api/fw/parse":
                body = self._body()
                return self._send(flashkit.fw_parse(JOB.log, (body.get("path") or "").strip()))
            if self.path == "/api/zfs/scan":
                body = self._body()
                return self._send(zfs_scan(JOB.log, (body.get("path") or "").strip()))
            if self.path == "/api/zfs/tree":
                body = self._body()
                return self._send(zfs_tree((body.get("path") or "").strip(),
                                           int(body.get("off"), 0), int(body.get("ln"), 0)))
            if self.path == "/api/zfs/file":
                body = self._body()
                return self._send(zfs_file(JOB.log, (body.get("path") or "").strip(),
                                           int(body.get("off"), 0), int(body.get("ln"), 0),
                                           (body.get("fp") or "").strip(),
                                           bool(body.get("b64"))))
            if self.path == "/api/zfs/export":
                body = self._body()
                return self._send(zfs_export(JOB.log, (body.get("path") or "").strip(),
                                             int(body.get("off"), 0), int(body.get("ln"), 0),
                                             (body.get("fp") or "").strip()))
            if self.path == "/api/fw/export":
                body = self._body()
                dst = flashkit.fw_export(JOB.log, (body.get("path") or "").strip(),
                                         body.get("which"), body.get("index"))
                return self._send({"ok": True, "path": dst})
            if self.path == "/api/root/probe":
                body = self._body()
                ok = flashkit.root_probe(JOB.log, (body.get("ip") or "192.168.0.1").strip())
                return self._send({"ok": ok})
            if self.path == "/api/root/cmd":
                body = self._body()
                out = flashkit.root_shell(JOB.log, (body.get("ip") or "192.168.0.1").strip(),
                                          body.get("cmd") or "")
                return self._send({"ok": True, "out": out})
            if self.path == "/api/root/at":
                body = self._body()
                b1, b2 = flashkit.root_at(JOB.log, (body.get("ip") or "192.168.0.1").strip(),
                                          body.get("at") or "")
                return self._send({"ok": True, "at1": b1, "at2": b2})
            if self.path == "/api/root/devmode":
                body = self._body()
                flashkit.root_devmode(JOB.log, (body.get("ip") or "192.168.0.1").strip(),
                                      int(body.get("n") or 0))
                return self._send({"ok": True})
            # ---- 串口终端 ----
            if self.path == "/api/serial/list":
                return self._send({"ports": SER.list_ports(),
                                   "bauds": serialkit.BAUDS,
                                   "status": SER.status(),
                                   "deps": serialkit.HAS_SERIAL})
            if self.path == "/api/serial/open":
                body = self._body()
                SER.open(body.get("port"), int(body.get("baud") or 115200))
                return self._send({"ok": True})
            if self.path == "/api/serial/send":
                body = self._body()
                SER.send(body.get("data") or "", newline=bool(body.get("newline", True)))
                return self._send({"ok": True})
            if self.path == "/api/serial/close":
                SER.close()
                return self._send({"ok": True})
            return self._send({"error": "not found"}, 404)
        except Exception as e:
            return self._send({"ok": False, "error": str(e)}, 500)

def _ensure_firewall_rule(port):
    """SMTP 中转需要对局域网开放端口；失败时打印手动命令（不阻断启动）"""
    name = "ZTE-ToolBox-SMS-Relay"
    subprocess.run(["netsh", "advfirewall", "firewall", "delete", "rule", "name=" + name],
                   capture_output=True, creationflags=NO_WINDOW)
    r = subprocess.run(["netsh", "advfirewall", "firewall", "add", "rule", "name=" + name,
                        "dir=in", "action=allow", "protocol=TCP",
                        "localport=" + str(port)],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode == 0:
        print("[OK] firewall rule '%s' (TCP %d) ensured" % (name, port))
        return True
    print("[WARN] firewall rule failed (need admin). Manual command:")
    print('  netsh advfirewall firewall add rule name="%s" dir=in action=allow protocol=TCP localport=%d' % (name, port))
    return False

def main():
    # pythonw 无控制台时 stdout/stderr 为 None，重定向到 service.log 避免 print 抛错
    log_path = os.path.join(BASE, "service.log")
    if sys.stdout is None or sys.stderr is None:
        lf = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = lf
    # Windows 控制台默认 GBK，直接 print ✔/✘ 会抛 UnicodeEncodeError 导致服务启动失败
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    # 配置了 SMTP 中转时须监听局域网网卡，否则设备推不到电脑
    relay_cfg = _relay_cfg()
    relay_on = bool(relay_cfg.get("host")) and bool(relay_cfg.get("to"))
    bind_addr = "0.0.0.0" if relay_on else "127.0.0.1"
    # 端口占用时依次向后重试，避免直接崩溃。
    # 2026-12-08 修复：HTTPServer 默认 allow_reuse_address=True 在 Windows 上
    # 会静默重复绑定同一端口（两个实例同时 LISTEN，请求随机落到旧实例），
    # 必须关掉它，端口冲突检测才会真实生效。
    ThreadingHTTPServer.allow_reuse_address = False
    srv = None
    real_port = PORT
    for p in range(PORT, PORT + 10):
        try:
            srv = ThreadingHTTPServer((bind_addr, p), Handler)
            real_port = p
            break
        except OSError:
            continue
    global REAL_PORT
    REAL_PORT = real_port  # 界面经 /api/version 显示真实端口，不再写死 8199
    if srv is None:
        print("[!] 端口 %d~%d 全部被占用，无法启动" % (PORT, PORT + 9))
        raise SystemExit(1)
    url = "http://127.0.0.1:%d" % real_port
    _dist = ""
    try:
        _dist = open(os.path.join(BASE, "DIST.txt"), encoding="utf-8", errors="replace").read().strip()
    except Exception:
        pass
    print("=" * 46)
    print("  中兴U10SPro_刷机包_便携版（端口 %d）" % real_port)
    print("  地址：%s" % url)
    print("  署名：玻哥网络技术工作室 · 非商业使用（见 LICENSE.txt）")
    if _dist:
        print("  分发编号：%s" % _dist)
    print("  无窗口常驻：请通过托盘图标或界面「退出服务」停止")
    print("=" * 46)
    # 启动自检：便携版只关心两套内置固件是否随包就位、MD5 是否一致
    import hashlib as _hl
    print("---- 内置固件自检 ----")
    for _k, (_label, _fname, _md5pfx) in BUILTIN_FWS.items():
        _p = os.path.join(BASE, "assets", "dl", _fname)
        if not os.path.isfile(_p):
            print("  [MISS] %s（文件缺失：%s）" % (_label, _fname))
        else:
            _h = _hl.md5()
            with open(_p, "rb") as _f:
                for _c in iter(lambda: _f.read(1 << 20), b""):
                    _h.update(_c)
            _ok = _h.hexdigest().startswith(_md5pfx)
            print("  [%s] %s（%s）" % ("OK" if _ok else "MD5不符", _label, _fname))
    if not serialkit.HAS_SERIAL:
        print("  ✘ 缺失 pyserial（串口终端/9008端口检测不可用）")
    if real_port != PORT:
        print("  · 端口 %d 被占用，已改用 %d" % (PORT, real_port))
    if relay_on:
        print("  · SMTP relay ON: device -> http://%s:%d/relay/sms" % (_lan_ip(), real_port))
        _ensure_firewall_rule(real_port)
    print("-" * 46)
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    # 升级通道：启动 30 秒后静默检查一次（不弹窗，仅日志提示）
    def _auto_update_check():
        time.sleep(30)
        c = update_check()
        if c.get("ok") and c.get("has_update"):
            JOB.log("升级通道：发现新版本 %s（当前 %s），可在侧栏「检查更新」中升级"
                    % (c.get("latest"), c.get("current")), "warn")
    threading.Thread(target=_auto_update_check, daemon=True).start()

    def _stop():
        SHUTDOWN.set()
        try:
            srv.shutdown()
        except Exception:
            pass
        tray.quit()

    # HTTP 服务跑子线程，主线程承载托盘消息循环；托盘不可用时降级为阻塞服务
    global SHUTDOWN_CB
    SHUTDOWN_CB = _stop
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not tray.run(url, log_path, _stop, title="中兴U10SPro_刷机包_便携版"):
        print("[i] 系统托盘不可用，服务继续常驻（从界面「退出服务」或结束进程停止）")
        SHUTDOWN.wait()
    try:
        srv.server_close()
    except Exception:
        pass

if __name__ == "__main__":
    main()

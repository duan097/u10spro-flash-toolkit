# -*- coding: utf-8 -*-
r"""排查诊断（原第1步自测 + 第2步自检 合并）：包完整性 + 本机环境，一份报告。
双击 排查诊断.bat 或网页「排查诊断」按钮运行；全程不插设备、不刷写。"""
import os
import sys
import time

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "诊断报告.txt")
lines = []
fails = []


def w(s=""):
    lines.append(str(s))
    print(s, flush=True)


def item(name, ok, detail="", warn=False):
    tag = "√" if ok else ("!" if warn else "X")
    w("  [%s] %-28s %s" % (tag, name, detail))
    if not ok and not warn:
        fails.append(name)
    return ok


w("=" * 60)
w("中兴U10SPro_刷机包_便携版 · 排查诊断  %s（不插设备 / 不刷写）" % time.strftime("%Y-%m-%d %H:%M:%S"))
w("署名：玻哥网络技术工作室 · 非商业使用（见 LICENSE.txt）")
w("合规：本工具仅限自有设备合法维护用途，禁止设备克隆、猫池/群控、非法入网、电信诈骗等违法活动，违者责任自负")
try:
    _dist = open(os.path.join(HERE, "DIST.txt"), encoding="utf-8", errors="replace").read().strip()
    if _dist:
        w("分发编号：%s" % _dist)
except Exception:
    pass
w("刷机请运行第2步「一键备份并刷固件」")
w("=" * 60)

# ---- 一、运行时与核心模块（进程内直接做，秒级） ----
w("\n一、运行时与核心模块")
w("  Python %s.%s.%s（内置便携 runtime，不依赖系统 Python）" % sys.version_info[:3])
try:
    import serial
    import usb.core
    import libusb_package
    item("USB/串口库导入", True, "pyusb + libusb + pyserial %s" % getattr(serial, "VERSION", "?"))
    usb_ready = True
except ImportError as e:
    item("USB/串口库导入", False, "%s —— runtime 不完整，请重新解压部署包" % e)
    usb_ready = False

# ---- 二、包完整性与固件 ----
w("\n二、包完整性与固件（MD5 终检）")
import hashlib

def md5_of(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()

FWS = [
    ("带短信屏显（MOD 完整版）", os.path.join(HERE, "assets", "dl", "U10SPro_BogeNet_MOD_full.bin"),
     "7a7e6635af1cfb0866d1d8969528537f"),
    ("不带短信屏显（简化去控 ADB）", os.path.join(HERE, "assets", "dl", "U10SPro_Lite_NoSMS_full.bin"),
     "f51afbf8"),
]
for label, p, want in FWS:
    if os.path.isfile(p):
        dg = md5_of(p)
        size = os.path.getsize(p)
        item("固件·%s" % label, dg.startswith(want[:8]),
             "%d 字节  MD5 %s%s" % (size, dg[:16] + "…", "  √一致" if dg.startswith(want) else "  X不符!"))
    else:
        item("固件·%s" % label, False, "缺失: %s" % os.path.basename(p))

for name, want in (("tloader.bin", 2088), ("u-boot.bin", 307464)):
    p = os.path.join(HERE, "assets", "dl", name)
    ok = os.path.isfile(p) and os.path.getsize(p) == want
    item("引导素材 %s" % name, ok,
         ("%d 字节" % os.path.getsize(p)) if os.path.isfile(p) else "缺失")

try:
    import json as _json
    m = _json.load(open(os.path.join(HERE, "manifest.json"), encoding="utf-8"))
    item("manifest 清单", True, "%d 个条目可解析" % (len(m) if hasattr(m, "__len__") else 1))
except Exception as e:
    item("manifest 清单", False, str(e))

# ---- 三、分区表静态校验 ----
w("\n三、分区表完整性")
try:
    sys.path.insert(0, HERE)  # 嵌入式 Python 的 ._pth 冻结了搜索路径，需手动加脚本目录
    import dlrescue
    parts = dlrescue.PARTS  # (mtd名, 分区名, offset, size) 四元组
    total = 0
    prev_end = 0
    contiguous = True
    for _mtd, pname, off, size in parts:
        if off != prev_end:
            contiguous = False
        prev_end = off + size
        total += size
    item("分区数量", len(parts) == 10, "%d 个分区" % len(parts))
    item("偏移连续性", contiguous, "0x%08X -> 0x%08X 首尾相接" % (parts[0][2], prev_end))
    fw_size = os.path.getsize(FWS[0][1]) if os.path.isfile(FWS[0][1]) else -1
    item("分区总大小=固件体积", total == fw_size, "%d 字节" % total)
    safe = getattr(dlrescue, "SAFE_PARTS", [])
    item("安全刷写白名单", len(safe) == 6, "%d 分区（保 IMEI/校准）: %s" % (len(safe), ", ".join(safe)))
except Exception as e:
    item("分区表校验", False, str(e))

# ---- 四、USB 设备枚举 ----
w("\n四、USB 设备（未插设备时为空属正常）")
if usb_ready:
    try:
        b = libusb_package.get_libusb1_backend()
        ds = list(usb.core.find(find_all=True, backend=b))
        vids = " | ".join("%04x:%04x" % (d.idVendor, d.idProduct) for d in ds)
        w("  共 %d 台: %s" % (len(ds), vids or "(none)"))
        w("  ※ 短接进 DL 时关注 19d2:0256（bootrom）；1403=正常固件 1225=zloader")
    except Exception as e:
        w("  枚举异常: %s" % e)
else:
    w("  （USB 库不可用，跳过）")

# ---- 五、磁盘空间 ----
w("\n五、磁盘空间")
try:
    import shutil
    drive = os.path.splitdrive(os.path.abspath(HERE))[0]
    fr = shutil.disk_usage(HERE).free / 1024 ** 3
    item("%s 盘剩余空间" % drive, fr >= 2, "%.2f GB（备份 10 分区约需 0.13GB）" % fr, warn=fr >= 2)
except Exception as e:
    item("磁盘空间", False, str(e))

# ---- 结论 ----
w("\n" + "=" * 60)
if fails:
    w("■ 诊断结论：失败 %d 项（%s）—— 先解决再刷机，把本报告截图反馈" % (len(fails), "、".join(fails)))
else:
    w("■ 诊断结论：全部通过 —— 包与环境就绪，可直接运行第2步「一键备份并刷固件」。")
w("=" * 60)

try:
    open(OUT, "w", encoding="utf-8").write("\n".join(lines))
    print("\n[报告已生成] %s" % OUT, flush=True)
except Exception as e:
    print("\n[报告写入失败] %s（窗口内容同样有效）" % e, flush=True)
sys.exit(1 if fails else 0)

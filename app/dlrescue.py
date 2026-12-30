# -*- coding: utf-8 -*-
"""
U10S Pro (ZX297520V3) DL 救砖通道 —— 自研 bootrom 通道 × DL 通道(Web Failsafe) 结合体

两通道互补关系：
  · 自研 bootrom 通道：设备任何程度的死砖（BootROM 永远活着）→ 短接/断电重插 →
    5A 连发握手 → Joselito 绕安全启动 → RAM 灌 tloader(stage1)+u-boot(stage2)，
    全程不碰 flash，是"进入权"。
  · DL 通道（Web Failsafe）：U-Boot 在 RAM 里跑起来后开 RNDIS 网卡，
    http://192.168.72.1 提供 /flash_chunk(擦除/写入) 与 /backup?part=(备份)，
    256KB 块整分区快刷（MB/s 级），是"施工队"。
  结合 = 全死亡救砖流水线：bringup() → flash()/backup()，一条龙完成。

实机验证：
  · bring-up 配方 2026-12-25/27 实证（_zxfixed/phase2.py + _dl_sup4.py）
  · /flash_chunk 分块刷写 2026-12-25 实证，3 分区回读校验全 MATCH
  · 分区表 = 定稿 10 分区（与 U10SPro_BogeNet_MOD_full.bin 布局一致）
"""
import hashlib
import os
import struct
import time
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DL_ASSETS = os.path.join(HERE, "assets", "dl")
FW_OUT = os.path.join(HERE, "fw_out")

# ---------- 定稿分区表（offset/size 与固件包 flash_rescue.py 一致） ----------
PARTS = [
    ("mtd0_zloader",    "zloader",    0x00000000, 0x00020000),
    ("mtd1_uboot",      "uboot",      0x00020000, 0x00100000),
    ("mtd2_uboot-mirr", "uboot-mirr", 0x00120000, 0x00100000),
    ("mtd3_nvrofs",     "nvrofs",     0x00220000, 0x00200000),
    ("mtd4_imagefs",    "imagefs",    0x00420000, 0x00800000),
    ("mtd5_rootfs",     "rootfs",     0x00C20000, 0x03000000),
    ("mtd6_resource",   "resource",   0x03C20000, 0x00800000),
    ("mtd7_userdata",   "userdata",   0x04420000, 0x01800000),
    ("mtd8_yaffs",      "yaffs",      0x05C20000, 0x00200000),
    ("mtd9_zterw",      "zterw",      0x05E20000, 0x02100000),
]
FULL_SIZE = 133300224
assert sum(p[3] for p in PARTS) == FULL_SIZE

# 救砖安全集：引导链 + 全部系统，跳过身份/数据区（IMEI/校准/短信不串号）
SAFE_PARTS = ["zloader", "uboot", "uboot-mirr", "imagefs", "rootfs", "resource"]

S1_BASE = 0x82000
S2_BASE = 0x21DF0000          # u-boot.bin 链接入口（mainline 布局）
S2_CHUNK = 0x20000
VID, PID_BOOTROM = 0x19D2, 0x0256

DEFAULT_FW = os.path.join(DL_ASSETS, "U10SPro_BogeNet_MOD_full.bin")


def _payload(name):
    p = os.path.join(DL_ASSETS, name)
    if not os.path.isfile(p):
        raise RuntimeError("缺少素材 %s（应在 %s）" % (name, DL_ASSETS))
    return open(p, "rb").read()


def _zx():
    """延迟导入 DL 协议库（assets/dl/zx_usb_download.py）"""
    import sys
    if DL_ASSETS not in sys.path:
        sys.path.insert(0, DL_ASSETS)
    import zx_usb_download as z
    return z


# ============ 1. 探测 ============
def scan(log, fast=False):
    """通道状态：USB bootrom 枚举 + Web Failsafe 可达性。
    fast=True：只做 Web Failsafe HTTP 快速探测（约 3 秒），跳过 USB 枚举/ipconfig 等慢步骤，
    用于通道前置确认——探不到立即提示短接，避免长时间静默。"""
    state = {"bootrom_usb": False, "bootrom_serial": None, "webfs": False,
             "webfs_http": None, "rndis": False}
    for url, tag in (("http://192.168.72.1/", "web"), ):
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                state["webfs"] = True
                state["webfs_http"] = r.status
        except Exception as e:
            state["webfs_http"] = "%s: %s" % (type(e).__name__, e)
    if state["webfs"]:
        log("Web Failsafe 已就绪：http://192.168.72.1/ —— 可直接 flash/backup", "ok")
        return state
    if fast:
        return state
    try:
        import usb.core
        import libusb_package
        dev = usb.core.find(idVendor=VID, idProduct=PID_BOOTROM,
                            backend=libusb_package.get_libusb1_backend())
        state["bootrom_usb"] = dev is not None
    except Exception as e:
        log("USB 扫描失败：%s" % e)
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            t = "%s %s" % (p.device, p.description)
            if "DL1" in t and "DL2" not in t:
                state["bootrom_serial"] = p.device
    except Exception:
        pass
    try:
        import subprocess
        r = subprocess.run(["ipconfig"], capture_output=True, text=True,
                           encoding="gbk", errors="replace", timeout=8)
        state["rndis"] = "192.168.72." in (r.stdout or "")
    except Exception:
        pass
    if state["bootrom_usb"]:
        log("BootROM 已上线（USB VID_19D2 PID_0256）—— 可直接 bringup", "ok")
    elif state["bootrom_serial"]:
        log("DL1 串口在：%s —— 可走串口 bringup" % state["bootrom_serial"])
    elif state["rndis"]:
        log("RNDIS 网卡在（192.168.72.x），Web 界面暂未应答 —— U-Boot 可能仍在启动")
    if not any([state["bootrom_usb"], state["bootrom_serial"], state["webfs"]]):
        log("未发现通道：请断电重插（救砖需先短接 BOOT 触点），工具会常驻等待", "err")
    return state


# ============ 2. 自研 bootrom 通道：RAM 自举进 U-Boot ============
def _sync_loop(tp, zx, log, max_s=10.0):
    """单句柄坚持到底：5A 连发，A5/A7 锁定；写超时=设备未就绪，继续"""
    t0 = time.time()
    while time.time() - t0 < max_s:
        try:
            tp.dev.write(tp.ep_out, bytes([0x5A]), timeout=300)
        except Exception as e:
            if "timeout" not in type(e).__name__.lower():
                return False
        try:
            ack = tp.read(1, timeout=50)
            if ack and ack[0] in (0xA5, 0xA7):
                log("握手锁定 0x%02X（耗时 %.2fs）" % (ack[0], time.time() - t0), "ok")
                return True
        except Exception:
            pass
        time.sleep(0.02)
    return False


def _open_usb_transport():
    try:
        import usb.core
        import libusb_package
    except ImportError as e:
        raise RuntimeError("USB 依赖缺失：pip install pyusb libusb-package（%s）" % e)
    d = usb.core.find(idVendor=VID, idProduct=PID_BOOTROM,
                      backend=libusb_package.get_libusb1_backend())
    if d is None:
        return None
    try:
        return _zx().UsbBulkTransport(d)
    except Exception:
        return None


def _bringup_usb(zx, s1_full, ub, log):
    """USB bulk 通道：常驻握手循环 + 两阶段 RAM 自举（_dl_sup4 配方）"""
    n = 0
    while True:
        tp = _open_usb_transport()
        if tp is None:
            return False
        n += 1
        log("[%02d] BootROM 在线，握手开火 ..." % n)
        if not _sync_loop(tp, zx, log, max_s=15.0):
            try:
                tp.close()
            except Exception:
                pass
            return False
        try:
            zx.do_joselito(tp, (S1_BASE + 0x1B8) | 1)
            log("Joselito 已关 secure boot", "step")
            zx.do_download(tp, s1_full, S1_BASE, chunk_size=zx.STAGE1_CHUNK)
            zx.do_jump(tp, S1_BASE)
            log("stage1 已跳转，tloader 重枚举中 ...")
        except Exception as e:
            log("流程异常：%r，丢句柄重试" % e, "err")
            try:
                tp.close()
            except Exception:
                pass
            return False
        tp.close()
        time.sleep(0.3)
        tp = None
        for _ in range(80):
            cand = _open_usb_transport()
            if cand is not None and _sync_loop(cand, zx, log, max_s=8.0):
                tp = cand
                break
            if cand is not None:
                try:
                    cand.close()
                except Exception:
                    pass
            time.sleep(0.05)
        if tp is None:
            log("重枚举后同步失败", "err")
            return False
        log("载入 u-boot %d B -> 0x%08X" % (len(ub), S2_BASE))
        zx.do_download(tp, ub, S2_BASE, chunk_size=S2_CHUNK)
        zx.do_jump(tp, S2_BASE)
        log("已发 RUN —— 等 RNDIS / Web Failsafe 上线", "ok")
        try:
            tp.close()
        except Exception:
            pass
        return True


def _bringup_serial(zx, s1_full, ub, log):
    """串口 DL1 兜底（phase2 配方）：主机无 libusb 权限或 USB 口被占时用"""
    from serial.tools import list_ports
    port = None
    for p in list_ports.comports():
        t = "%s %s" % (p.device, p.description)
        if "DL1" in t and "DL2" not in t:
            port = p.device
    if not port:
        return False
    log("串口通道：%s" % port)
    import serial
    s = serial.Serial(port, 115200, timeout=0.05, write_timeout=0.5)
    try:
        s.setDTR(True); s.setRTS(True)
    except Exception:
        pass
    tp = zx.SerialTransport(s)
    if not zx.wait_for_handshake(tp, max_wait=20, banner="BootROM"):
        s.close()
        log("BootROM 串口握手失败", "err")
        return False
    zx.do_download(tp, s1_full, S1_BASE, chunk_size=zx.STAGE1_CHUNK)
    zx.do_jump(tp, S1_BASE)
    log("stage1 已跳转，收信标 ...")
    time.sleep(0.5)
    beacons = []
    t0 = time.time()
    while time.time() - t0 < 3:
        d = tp.read(1, timeout=40)
        if d and 0xB0 <= d[0] <= 0xB3:
            beacons.append(d[0])
    log("信标：%s" % [hex(x) for x in beacons])
    if not zx.wait_for_handshake(tp, max_wait=15, banner="Openloader"):
        s.close()
        log("openloader 同步失败", "err")
        return False
    zx.do_download(tp, ub, S2_BASE, chunk_size=S2_CHUNK)
    zx.do_jump(tp, S2_BASE)
    log("已发 RUN —— 等 RNDIS / Web Failsafe 上线", "ok")
    try:
        tp.close()
    except Exception:
        pass
    return True


def bringup(log, wait_s=180):
    """完整 bring-up：常驻等待设备 → 握手 → tloader → u-boot → 确认 Web Failsafe"""
    zx = _zx()
    s1 = _payload("tloader.bin")
    ub = _payload("u-boot.bin")
    hdr = bytearray(zx.build_default_header(len(s1), (S1_BASE + 0x1B8) | 1))
    hdr[0] = 0xDA
    hdr[1] = 0xD0
    s1_full = bytes(hdr) + s1
    log("素材：stage1 %dB + u-boot %dB（Joselito 绕安全启动，全程只写 RAM）"
        % (len(s1_full), len(ub)), "step")
    deadline = time.time() + wait_s
    up = False
    log("等待设备接入（窗口 %d 秒）：请让设备【断电 → 短接 BOOT 触点 → 保持短接插 USB】" % wait_s, "warn")
    hb = time.time()
    while time.time() < deadline and not up:
        up = _bringup_usb(zx, s1_full, ub, log) or _bringup_serial(zx, s1_full, ub, log)
        if not up:
            time.sleep(0.2)
            if time.time() - hb >= 10:
                hb = time.time()
                log("等待设备中…（剩余 %d 秒）抓到 bootrom 后自动继续，无需其他操作"
                    % max(1, int(deadline - time.time())), "step")
    if not up:
        raise RuntimeError("%d 秒内未能完成 bring-up（确认已断电重插 + 短接 BOOT 触点）" % wait_s)
    # 等 Web Failsafe 应答（ping 不通是正常的，U-Boot 不回 ICMP）
    log("等待 http://192.168.72.1/ 应答 ...")
    t0 = time.time()
    while time.time() - t0 < 60:
        try:
            with urllib.request.urlopen("http://192.168.72.1/", timeout=3) as r:
                log("★ Web Failsafe 就绪（HTTP %s）—— 可执行 flash / backup" % r.status, "ok")
                return True
        except Exception:
            time.sleep(1.0)
    log("60 秒未见 Web 应答 —— U-Boot 可能需要手动开浏览器到 http://192.168.72.1/", "err")
    return False


# ============ 3. DL 通道（Web Failsafe）：擦写 / 备份 ============
def _host(host):
    return "http://" + (host or "192.168.72.1")


def _post_chunk(base, mode, part, offset, data=None, length=None, timeout=90):
    boundary = uuid.uuid4().hex
    body = bytearray()
    fields = [("mode", mode), ("part", part), ("offset", str(offset))]
    if length is not None:
        fields.append(("len", str(length)))
    for k, v in fields:
        body += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                 % (boundary, k, v)).encode()
    if data is not None:
        body += ('--%s\r\nContent-Disposition: form-data; name="chunk"; filename="chunk.bin"\r\n'
                 'Content-Type: application/octet-stream\r\n\r\n' % boundary).encode()
        body += data
        body += b'\r\n'
    body += ('--%s--\r\n' % boundary).encode()
    req = urllib.request.Request(
        base + '/flash_chunk', data=bytes(body),
        headers={'Content-Type': 'multipart/form-data; boundary=' + boundary})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def flash_image(log, fw_path, parts=None, host=None, verify=True, ctx=None):
    """整包/分区刷写：按定稿分区表切片 → erase(1MB 步进) + write(256KB 块) → /backup 回读校验"""
    fw = fw_path or DEFAULT_FW
    if not os.path.isfile(fw):
        raise RuntimeError("固件不存在：%s" % fw)
    image = open(fw, "rb").read()
    if len(image) != FULL_SIZE:
        log("警告：镜像 %d B ≠ 定稿整包 %d B，按分区偏移切片仍可刷，请确认来源"
            % (len(image), FULL_SIZE), "err")
    base = _host(host)
    sel = [p for p in PARTS if p[1] in (parts or SAFE_PARTS)]
    log("刷写 %s → %d 个分区：%s" % (os.path.basename(fw), len(sel),
        ", ".join(p[1] for p in sel)), "step")
    results = []
    for name, part, off, size in sel:
        seg = image[off:off + size]
        md5 = hashlib.md5(seg).hexdigest()
        log("· %s（0x%08X，%.1f MB，MD5 %s）" % (part, off, size / 1048576.0, md5[:8]), "step")
        # 预检：现网内容与固件切片一致 → 无需写入（zloader 被 u-boot 硬保护，
        # 若固件未改它则跳过即无损；同时减少写入量与 NAND 磨损）
        cur = verify_part(log, part, seg, host)
        if cur is True:
            log("  ✔ 现网与固件一致，无需写入——跳过（0 擦写，零风险）", "ok")
            results.append({"part": part, "md5": md5, "verify": True, "skipped": True})
            continue
        if cur is False:
            log("  现网与固件不同 → 需要写入", "info")
        else:
            log("  现网回读失败 → 直接按需写入", "warn")
        ok = None
        attempt = 0
        # 自动重试：回读校验未过 → 重新擦除→写入→回读，最多 3 次（偶发误码自愈，真坏块才升级人工）
        for attempt in range(1, 4):
            if attempt > 1:
                log("  ⚠ 校验未过，自动重试 %d/2：重新擦除 → 写入 → 回读" % (attempt - 1), "warn")
            try:
                # 擦除
                E = 1024 * 1024
                o = 0
                while o < size:
                    ln = min(E, size - o)
                    _post_chunk(base, "erase", part, o, length=ln)
                    o += ln
                # 写入（设备端回读校验）
                C = 256 * 1024
                o = 0
                n = (size + C - 1) // C
                t0 = time.time()
                while o < size:
                    resp = _post_chunk(base, "write", part, o, data=seg[o:o + C])
                    if resp and "ok" not in resp.lower() and resp.strip():
                        log("  ⚠ 写入响应异常 @%d：%r" % (o, resp[:80]), "err")
                    o += C
                    if (o // C) % 32 == 0 or o >= size:
                        rate = o / 1048576.0 / max(0.1, time.time() - t0)
                        log("  写入 %d/%d 块（%.2f MB/s）" % (o // C, n, rate))
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    pass
                if "write-protected" in body:
                    log("%s：✘ u-boot 拒绝写入（分区硬保护），且现网内容与固件不一致。" % part, "err")
                    raise RuntimeError(
                        "分区 %s 被 Web Failsafe u-boot 硬保护（仅 zloader），"
                        "且本固件的 %s 与设备现有内容不同——此固件包与当前引导链不兼容，"
                        "请把 fw_out 备份与固件信息发给协助者确认刷写方案。" % (part, part))
                raise
            if verify:
                log("  回读校验中（/backup）...")
                ok = verify_part(log, part, seg, host)
                if ok is True:
                    break
            else:
                ok = None
                break
        results.append({"part": part, "md5": md5, "verify": ok, "attempts": attempt})
        if ok is True or ok is None:
            log("%s：%s" % (part, "✔ 校验 MATCH" if ok is True else "✔ 写入完成（未校验）"), "ok")
        else:
            log("%s：✘ 校验连续 3 次未过（疑似 NAND 坏块），已自动停止——设备保持在 Failsafe 可恢复状态" % part, "err")
            try:
                extra = dict(ctx or {})
                extra.setdefault("镜像文件", os.path.basename(fw))
                badblock_report(log, part, seg, host, attempts=attempt, extra=extra)
            except Exception as e:
                log("  坏块报告生成失败：%s" % e, "err")
            raise RuntimeError(
                "分区 %s 回读校验连续 3 次未通过（疑似 NAND 坏块）。"
                "坏块分析报告已存到 fw_out 目录，可发给协助者快速定位。" % part)
    return results


def verify_part(log, part, expect_data, host=None):
    """经 /backup 回读分区并与期望数据比对"""
    base = _host(host)
    try:
        with urllib.request.urlopen(base + "/backup?part=" + part, timeout=600) as r:
            got = r.read()
        if len(got) != len(expect_data):
            log("  回读长度 %d ≠ %d" % (len(got), len(expect_data)), "err")
            return False
        return hashlib.md5(got).hexdigest() == hashlib.md5(expect_data).hexdigest()
    except Exception as e:
        log("  回读失败：%s: %s" % (type(e).__name__, e), "err")
        return None


def badblock_report(log, part, seg, host=None, attempts=None, extra=None):
    """校验失败后的坏块分析报告：逐块（256KB）比对定位不一致偏移，落盘 fw_out。
    报告为「援助凭证」：小白可直接整份发给协助者，无需理解内容。"""
    rec = ["=" * 60,
           "U10SPro 坏块分析报告  " + time.strftime("%Y-%m-%d %H:%M:%S"),
           "分区：%s" % part]
    p = next((x for x in PARTS if x[1] == part), None)
    if p:
        rec.append("分区表位置：偏移 0x%08X  大小 %d B" % (p[2], p[3]))
    rec.append("期望 MD5：%s" % hashlib.md5(seg).hexdigest())
    mismatch = []
    try:
        with urllib.request.urlopen(_host(host) + "/backup?part=" + part, timeout=600) as r:
            got = r.read()
        rec.append("回读长度：%d B（期望 %d B）" % (len(got), len(seg)))
        rec.append("回读 MD5：%s" % hashlib.md5(got).hexdigest())
        B = 256 * 1024
        for o in range(0, max(len(seg), len(got)), B):
            if seg[o:o + B] != got[o:o + B]:
                mismatch.append(o)
        rec.append("不一致块（256KB 粒度）：%d 个" % len(mismatch))
        for o in mismatch[:64]:
            rec.append("  0x%08X（第 %d 块）" % (o, o // B))
        if len(mismatch) > 64:
            rec.append("  …（其余 %d 块略）" % (len(mismatch) - 64))
        rec.append("判读：不一致块连续成片 → NAND 坏块；随机散布 → 多为通道/时序异常")
    except Exception as e:
        rec.append("回读失败：%s: %s（设备可能掉电，报告仅含期望值供比对）" % (type(e).__name__, e))
    if attempts:
        rec.append("写入尝试次数：%d（含自动重试）" % attempts)
    if extra:
        for k, v in (extra or {}).items():
            rec.append("%s：%s" % (k, v))
    rec.append("处理建议：重跑任务看是否复现同一偏移——同位置复现=真坏块；"
               "可用 fw_out 备份回刷救援。本报告与 backup_*.bin 一并留存。")
    rec.append("求助方式：把本报告文件整份发给协助者即可（配合 fw_out 内该分区 backup_*.bin）")
    txt = "\n".join(rec) + "\n"
    os.makedirs(FW_OUT, exist_ok=True)
    path = os.path.join(FW_OUT, "badblock_%s_%s.log" % (part, time.strftime("%Y%m%d_%H%M%S")))
    with open(path, "w", encoding="utf-8") as f:
        f.write(txt)
    log("坏块分析报告已生成：%s" % path, "warn")
    return path


def backup_part(log, part, out_dir=None, host=None):
    """经 /backup?part= 备份单分区到 fw_out/"""
    base = _host(host)
    os.makedirs(out_dir or FW_OUT, exist_ok=True)
    with urllib.request.urlopen(base + "/backup?part=" + part, timeout=600) as r:
        data = r.read()
    dst = os.path.join(out_dir or FW_OUT, "backup_%s_%s.bin"
                       % (part, time.strftime("%Y%m%d_%H%M%S")))
    open(dst, "wb").write(data)
    log("✔ %s 已备份：%d B，MD5 %s → %s" % (part, len(data),
        hashlib.md5(data).hexdigest()[:8], dst), "ok")
    return dst


def backup_all(log, out_dir=None, host=None, parts=None):
    sel = [p for p in PARTS if p[1] in (parts or [p[1] for p in PARTS])]
    out = []
    for _, part, _, _ in sel:
        out.append(backup_part(log, part, out_dir, host))
    return out


def reboot(log, host=None):
    base = _host(host)
    try:
        urllib.request.urlopen(base + "/reboot", timeout=10)
        log("重启命令已发（刷完必须断电冷启动：拔下停 3 秒再插）", "ok")
    except Exception as e:
        log("重启：%s: %s（多数情况命令已送达）" % (type(e).__name__, e))

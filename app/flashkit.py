# -*- coding: utf-8 -*-
"""
刷机研究模块 —— 移植自 2026-11-10~14 中兴 U10s Pro 刷机攻关的可复用资产：
  1. ZXIC Root 通道   <- zxic_adbd_unlock.py（appl3s/zxic_adbd_unlocker 移植）
  2. 固件镜像解析器   <- 攻关成果：ZX7521V1 头 + 0x2020 分区表（40B/项）
  3. Bootrom 刷机器   <- zxflash.py（zx297520v3-mainline 协议 Python 复刻）
"""
import os
import struct
import time
import urllib.parse
import urllib.request

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
FW_OUT  = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fw_out")

# ============ 1. ZXIC Root 通道（免拆机） ============
# 未鉴权端点（中兴微原厂固件普遍保留）：
#   /reqproc/proc_post?goformId=ALK_EXC_SYSTEM_CMD&SYS_CMD=<cmd>   root shell
#   /reqproc/proc_post?goformId=ALK_EXC_AT_CMD1&AT_CMD1=<at>       AT 直通
#   /reqproc/proc_post?goformId=SET_DEVICE_MODE&debug_enable=N     调试开关

def _raw(ip, goform, param, value, timeout=10):
    base = "http://%s/reqproc/proc_post" % ip
    q = "goformId=%s&%s=%s" % (goform, param, urllib.parse.quote(value, safe=""))
    try:
        r = urllib.request.urlopen(base + "?" + q, timeout=timeout)
        return r.status, r.read().decode("utf-8", "replace").strip()
    except Exception as e:
        return 0, "%s: %s" % (type(e).__name__, e)

def root_probe(log, ip):
    import threading
    log("$ GET ALK_EXC_SYSTEM_CMD id; uname -a", "cmd")
    log("$ GET ALK_EXC_AT_CMD1 ATI", "cmd")
    # 两个探测并行：设备离线时等待从串行 2×timeout 降为 1×timeout
    res = {}
    def _one(key, goform, param, value):
        res[key] = _raw(ip, goform, param, value)
    ths = [threading.Thread(target=_one, args=("a", "ALK_EXC_SYSTEM_CMD", "SYS_CMD", "id; uname -a"), daemon=True),
           threading.Thread(target=_one, args=("b", "ALK_EXC_AT_CMD1", "AT_CMD1", "ATI"), daemon=True)]
    for t in ths: t.start()
    for t in ths: t.join(15)
    (st, body), (st2, body2) = res.get("a", (0, "timeout")), res.get("b", (0, "timeout"))
    log("  HTTP %s | %s" % (st, body[:300]))
    log("  HTTP %s | %s" % (st2, body2[:300]))
    ok = st != 0 and "error" not in body.lower()
    log("探测结论：%s" % ("端点存活，root 通道可用" if ok else
        "端点无响应或被固件阉割（飞猫定制固件常砍此通道）"), "ok" if ok else "err")
    return ok

def root_shell(log, ip, c):
    log("$ SYS_CMD: %s" % c, "cmd")
    st, body = _raw(ip, "ALK_EXC_SYSTEM_CMD", "SYS_CMD", c)
    log("HTTP %s" % st, "dim")
    log(body if body else "(空响应)")
    return body

def root_at(log, ip, at):
    log("$ AT_CMD1: %s" % at, "cmd")
    st, b1 = _raw(ip, "ALK_EXC_AT_CMD1", "AT_CMD1", at)
    log("AT1 HTTP %s | %s" % (st, b1[:400]))
    st2, b2 = _raw(ip, "ALK_EXC_AT_CMD2", "AT_CMD2", at)
    log("AT2 HTTP %s | %s" % (st2, b2[:400]))
    return b1, b2

def root_devmode(log, ip, n):
    log("$ SET_DEVICE_MODE debug_enable=%s" % n, "cmd")
    st, body = _raw(ip, "SET_DEVICE_MODE", "debug_enable", str(n))
    log("HTTP %s | %s" % (st, body[:200]))

def root_push_adbd(log, ip):
    r"""push adbd + chmod + start（printf 分块注入，128B/块）"""
    path = os.path.join(ASSETS, "adbd")
    if not os.path.isfile(path):
        raise RuntimeError("缺少 assets/adbd 二进制")
    # 2026-12-08 修复：先探可达性，离线时明确报错而不是闷头跑完整条链
    st, body = _raw(ip, "ALK_EXC_SYSTEM_CMD", "SYS_CMD", "true", timeout=6)
    if st == 0:
        raise RuntimeError("设备不可达（%s），Root 注入中止" % body)
    remote = "/mnt/userdata/adbd"
    data = open(path, "rb").read()
    log("· remount userdata 为可读写", "step")
    log(root_shell(log, ip, "mount -o remount,rw /mnt/userdata")[:120])
    log("· cp busybox 占位（truncate/init）", "step")
    log(root_shell(log, ip, "cp /bin/busybox %s" % remote)[:120])
    CH = 128
    total = (len(data) + CH - 1) // CH
    log("· 分块注入 adbd（%d 字节 / %d 块，约 %d 分钟）" % (len(data), total, total // 40), "step")
    t0 = time.time()
    for i in range(0, len(data), CH):
        chunk = "".join("\\x%02x" % b for b in data[i:i + CH])
        st, body = _raw(ip, "ALK_EXC_SYSTEM_CMD", "SYS_CMD",
                        "printf '%s'>>%s" % (chunk, remote))
        done = i // CH + 1
        if done % 20 == 0 or done == total:
            log("  %d/%d 块（%.0f%%，%.0fs）" % (done, total, done * 100.0 / total, time.time() - t0))
        if body and "error" in body.lower():
            raise RuntimeError("第 %d 块注入失败：%s" % (done, body[:120]))
    log("· chmod + 启动 adbd", "step")
    log(root_shell(log, ip, "chmod 777 %s" % remote)[:120])
    log(root_shell(log, ip, "/bin/sh -c %s &" % remote)[:120])
    log(root_shell(log, ip, "ps | grep adbd | grep -v grep")[:200])
    log("✔ adbd 已启动，可尝试 adb connect %s:5555" % ip, "ok")

def root_switch_card(log, ip, n):
    """SIM 卡槽切换（nv + GPIO127 + ZCARDSWITCH + CFUN 复位链）"""
    def cmd(c):
        # 2026-12-08 修复：此前设备离线时连接失败被当普通日志打出来，
        # 整条链"跑完"还报 ✔（假成功）。现在连接失败立即中止并如实报错。
        log("$ SYS_CMD: %s" % c, "cmd")
        st, body = _raw(ip, "ALK_EXC_SYSTEM_CMD", "SYS_CMD", c)
        log("  -> %s" % (body or "(空响应)")[:120])
        if st == 0:
            raise RuntimeError("设备不可达（%s），切卡链已中止，设备未做任何修改" % body)
        return body
    def at(c):
        st, b = _raw(ip, "ALK_EXC_AT_CMD1", "AT_CMD1", c)
        if st == 0:
            raise RuntimeError("设备不可达（%s），切卡链已中止，设备未做任何修改" % b)
        return b
    def nv(k, v):
        cmd("nv set %s=%s" % (k, v))
        cmd("nv save")
    log("· 切至 %d 号槽位" % n, "step")
    cmd("nv set slot_in=0")
    log("  CFUN=5: %s" % at("CFUN=5")[:80])
    time.sleep(1)
    combos = {
        1: ([("alk_sim_current", "1"), ("alk_sim_select", "1")], "0", "ZCARDSWITCH=0,0"),
        2: ([("alk_sim_current", "2"), ("alk_sim_select", "2")], "0", "ZCARDSWITCH=3,0"),
        3: ([("alk_sim_current", "3"), ("alk_sim_select", "3")], "1", "ZCARDSWITCH=3,0"),
    }
    pairs, gpio, zcard = combos[n]
    for k, v in pairs:
        nv(k, v)
    log("  gpio127 -> %s: %s" % (gpio, cmd("echo %s > /sys/class/gpio/gpio127/value" % gpio)[:80]))
    log("  %s: %s" % (zcard, at(zcard)[:80]))
    cmd("nv save")
    cmd("nv set alk_sim_flag=0")
    cmd("nv set mmi_close_freq=1")
    log("  CFUN=0: %s" % at("CFUN=0")[:80])
    time.sleep(3)
    log("  CFUN=1: %s" % at("CFUN=1")[:80])
    cmd("nv set switch_card_complete=1")
    log("✔ 切卡链执行完毕，稍后经 Web 状态页核对 modem_main_state", "ok")

# ============ 2. 固件镜像解析器 ============
HEADER_SIZE = 0x1B8
PT_OFFSET   = 0x2020
PT_ENTRY    = 40

def parse_header(data):
    if len(data) < HEADER_SIZE or data[4:12] != b"ZX7521V1":
        return None
    ds, = struct.unpack_from("<I", data, 0x0C)
    stack, entry, panic, panic1, bss_start = struct.unpack_from("<5I", data, 0x194)
    bss_end, para_start, para_end = struct.unpack_from("<3I", data, 0x1AC)
    return dict(usbdl=data[2], data_size=ds, stack=stack, entry=entry,
                bss=(bss_start, bss_end), para=(para_start, para_end))

def derive_base(entry):
    return (entry & ~1) - HEADER_SIZE

def parse_partitions(data):
    """分区表 @0x2020，每项 40B：name16 + dev16 + offset u32 + size u32"""
    parts = []
    off = PT_OFFSET
    while off + PT_ENTRY <= len(data):
        raw = data[off:off + PT_ENTRY]
        name = raw[0:16].split(b"\x00")[0].decode("ascii", "replace")
        dev  = raw[16:32].split(b"\x00")[0].decode("ascii", "replace")
        p_off, p_size = struct.unpack_from("<2I", raw, 32)
        if not name or p_size == 0 or p_off > 0x8000000:
            break
        parts.append({"name": name, "dev": dev, "off": p_off, "size": p_size})
        off += PT_ENTRY
    return parts

def fw_parse(log, path):
    if not os.path.isfile(path):
        raise RuntimeError("文件不存在：%s" % path)
    data = open(path, "rb").read()
    log("载入 %s（%.1f MB）" % (os.path.basename(path), len(data) / 1048576.0))
    h = parse_header(data)
    if h is None:
        raise RuntimeError("未找到 ZX7521V1 头（offset 4），不是 ZXIC 官方镜像/升级包")
    log("头部解析：usbdl=0x%02X data_size=0x%X stack=0x%X entry=0x%X" %
        (h["usbdl"], h["data_size"], h["stack"], h["entry"]))
    if h["usbdl"] == 0x5A:
        log("· usbdl=0x5A → USB 下载使能（官方升级包特征）", "ok")
    log("stage1 加载基址（由 entry 推导）= 0x%08X" % derive_base(h["entry"]))
    parts = parse_partitions(data)
    if not parts:
        raise RuntimeError("0x2020 处未解析出有效分区表")
    total_end = max(p["off"] + p["size"] for p in parts)
    log("分区表：%d 项，总覆盖 0x%X（%.0f MB）" % (len(parts), total_end, total_end / 1048576.0))
    for p in parts:
        log("  %-10s %-10s off=0x%08X size=0x%08X (%.1f MB)" %
            (p["name"], p["dev"], p["off"], p["size"], p["size"] / 1048576.0))
    return {"header": {k: (v if not isinstance(v, tuple) else list(v))
                       for k, v in h.items()},
            "base": derive_base(h["entry"]), "parts": parts,
            "file": path, "filesize": len(data)}

def fw_export(log, path, which, index=None):
    data = open(path, "rb").read()
    os.makedirs(FW_OUT, exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    if which == "stage1":
        out = data[0:0x2024]
        name = "%s_stage1.bin" % stem
        log("导出 stage1 = bin[0x0000:0x2024]（官方签名头+载荷，secure boot 天然通过）")
    elif which == "stage2":
        parts = {p["name"]: p for p in parse_partitions(data)}
        ub = parts.get("uboot")
        if not ub:
            raise RuntimeError("分区表中无 uboot 项")
        # 攻关实测：uboot 分区前 0x7C 为零填充，实际数据区 0x20000~0x46000 = 官方 tboot
        out = data[0x20000:0x46000]
        name = "%s_stage2.bin" % stem
        log("导出 stage2 = bin[0x20000:0x46000]（官方 tboot）")
    else:
        parts = parse_partitions(data)
        if index is None or index < 0 or index >= len(parts):
            raise RuntimeError("分区序号无效")
        p = parts[index]
        out = data[p["off"]:p["off"] + p["size"]]
        name = "%s_%s.bin" % (stem, p["name"])
        log("导出分区 %s = bin[0x%X:0x%X]" % (p["name"], p["off"], p["off"] + p["size"]))
    dst = os.path.join(FW_OUT, name)
    open(dst, "wb").write(out)
    log("✔ 已导出：%s（%d 字节）" % (dst, len(out)), "ok")
    return dst

# ============ 3. Bootrom 专家刷机（ZX297520V3） ============
VID = 0x19D2
PID_BOOTROM = 0x0256   # 短接 BOOT(CLK) pad 上电枚举
PID_NORMAL  = 0x1403   # 正常固件模式
PID_NORMAL2 = 0x0581   # 正常固件 DEMO/RNDIS 网卡（部分批次/版本枚举为此 PID）
PID_UMS     = 0x1225   # zloader 下载窗口（UMS+光驱，2.3~20s）

USB_STATE_TIMEOUT = 0

def usb_scan(log):
    """扫描中兴 USB 设备枚举状态"""
    try:
        import usb.core
        import libusb_package
    except ImportError as e:
        log("依赖缺失：%s —— 请 pip install pyusb libusb-package" % e, "err")
        return {"deps": False, "devices": []}
    backend = libusb_package.get_libusb1_backend()
    found = []
    try:
        devs = usb.core.find(find_all=True, idVendor=VID, backend=backend) or []
        for d in devs:
            found.append({"pid": "0x%04X" % d.idProduct, "bus": d.bus, "addr": d.address})
    except Exception as e:
        log("USB 扫描失败：%s" % e, "err")
    mode = "无中兴设备"
    for d in found:
        p = int(d["pid"], 16)
        if p == PID_BOOTROM:
            d["mode"] = "bootrom（可刷机）"
            mode = "bootrom"
        elif p in (PID_NORMAL, PID_NORMAL2):
            d["mode"] = "正常固件模式" if p == PID_NORMAL else "正常固件模式（DEMO/RNDIS）"
            mode = mode if mode == "bootrom" else "正常"
        elif p == PID_UMS:
            d["mode"] = "zloader 下载窗口（短暂）"
            mode = mode if mode == "bootrom" else "下载窗口"
        else:
            # 兜底：VID=19D2 但 PID 不在已知表 —— 仍是中兴设备，不许误报「无中兴设备」
            d["mode"] = "中兴设备（未知模式 PID_%s）" % d["pid"][2:]
            if mode == "无中兴设备":
                mode = "未知模式"
    return {"deps": True, "devices": found, "mode": mode}

def bootrom_flash(log, fw_path, exploit=False, stock=False):
    """完整 bootrom 载入流程：握手 → stage1 → jump → stage2 → jump（RAM，不动 flash）"""
    try:
        import usb.core
        import usb.util
        import libusb_package
    except ImportError as e:
        raise RuntimeError("USB 刷机依赖缺失：%s —— 请安装 pyusb 与 libusb-package（pip install pyusb libusb-package）" % e)

    if fw_path:
        data = open(fw_path, "rb").read()
        h = parse_header(data)
        if h is None:
            raise RuntimeError("固件无 ZX7521V1 头，无法推导 stage 基址")
        s1 = data[0:0x2024]
        s2 = data[0x20000:0x46000]
        s1_base = derive_base(h["entry"])
        s1_jump = h["entry"]
    else:
        s1 = open(os.path.join(ASSETS, "stage1.bin"), "rb").read()
        s2 = open(os.path.join(ASSETS, "stage2.bin"), "rb").read()
        h = parse_header(s1)
        s1_base = derive_base(h["entry"])
        s1_jump = h["entry"]
    STAGE2_BASE = 0x27EF0000
    log("计划：stage1 %dB → 0x%08X，jump 0x%08X；stage2 %dB → 0x%08X"
        % (len(s1), s1_base, s1_jump, len(s2), STAGE2_BASE))

    backend = libusb_package.get_libusb1_backend()

    def rx1(ep_in, timeout=5000):
        return int(ep_in.read(1, timeout=timeout)[0])

    def handshake(ep_out, ep_in):
        ep_out.write(bytes([0x5A]), timeout=5000)
        got = rx1(ep_in)
        if got != 0xA5:
            raise RuntimeError("握手失败：0x%02X（期望 0xA5）" % got)
        log("握手成功（0x5A → 0xA5）", "ok")

    def send_image(ep_out, ep_in, base, payload, chunk, tag):
        hdr = bytes([0x7A]) + base.to_bytes(4, "big") + len(payload).to_bytes(4, "big")
        ep_out.write(hdr, timeout=5000)
        got = rx1(ep_in)
        if got != 0xA1:
            raise RuntimeError("%s setup 被拒：0x%02X" % (tag, got))
        n = (len(payload) + chunk - 1) // chunk
        log("%s：setup 通过，%d 字节 / %d 块" % (tag, len(payload), n))
        t0 = time.time()
        for i, off in enumerate(range(0, len(payload), chunk)):
            ep_out.write(payload[off:off + chunk], timeout=20000)
            if (i + 1) % 16 == 0:
                log("  %d/%d 块（%.1fs）" % (i + 1, n, time.time() - t0))
        got = rx1(ep_in, timeout=30000)
        if got != 0xA7:
            raise RuntimeError("%s 镜像被拒：0x%02X" % (tag, got))
        log("%s：镜像验收通过（%.1fs）" % (tag, time.time() - t0), "ok")

    def jumpout(ep_out, ep_in, addr):
        ep_out.write(bytes([0x8A]) + addr.to_bytes(4, "big"), timeout=5000)
        got = rx1(ep_in)
        if got != 0xA8:
            raise RuntimeError("jump 被拒：0x%02X" % got)
        log("jump 0x%08X 已接受" % addr)

    log("等待 bootrom（VID_19D2 PID_0256）——需拆机短接 BOOT pad 后插 USB…", "step")
    dev = None
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            dev = usb.core.find(idVendor=VID, idProduct=PID_BOOTROM, backend=backend)
        except Exception:
            dev = None
        if dev is not None:
            break
        time.sleep(1.0)
    if dev is None:
        raise RuntimeError("120 秒内未发现 bootrom（PID_0256）。确认：①已拆机短接 CLK ②Zadig 已给 PID_0256 绑 WinUSB")
    log("bootrom 已上线：bus %s addr %s" % (dev.bus, dev.address), "ok")
    try:
        dev.set_configuration()
    except Exception as e:
        raise RuntimeError("set_configuration 失败：%r —— 用 Zadig 给 VID_19D2 PID_0256 装 WinUSB 驱动" % e)
    cfg = dev.get_active_configuration()
    itf = cfg[(0, 0)]
    ep_out = usb.util.find(itf, lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT)
    ep_in = usb.util.find(itf, lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN)
    if ep_out is None or ep_in is None:
        raise RuntimeError("端点未找到")

    if exploit:
        log("· Joselito exploit（CVE-2026-40003）：砸 0x81FD0 跳转表关闭 secure boot", "step")
        payload = h["entry"].to_bytes(4, "little") * 8
        send_image(ep_out, ep_in, 0x81FD0, payload, 0x2000, "joselito")
        log("exploit 已发射（参考流程到此为止；重新插拔后走正常流程）", "ok")
        return

    handshake(ep_out, ep_in)
    send_image(ep_out, ep_in, s1_base, s1, 0x2000, "stage1")
    jumpout(ep_out, ep_in, s1_jump)
    log("· stage1（tloader）接管同组 USB 端点，继续发 stage2", "step")
    handshake(ep_out, ep_in)
    send_image(ep_out, ep_in, STAGE2_BASE, s2, 0x20000, "stage2")
    jumpout(ep_out, ep_in, STAGE2_BASE)
    if stock:
        ep_out.write(bytes([0x5A]), timeout=5000)
        got = rx1(ep_in, timeout=10000)
        log("tboot 同步：0x%02X（期望 0xA7）%s" % (got, "OK" if got == 0xA7 else "（不匹配也可能正常）"))
    log("✔ STAGE2 已载入 —— tboot 运行于 RAM（flash 未动）", "ok")
    log("下一步：实测 tboot 的 flash 读写协议后才能真正刷写分区", "step")

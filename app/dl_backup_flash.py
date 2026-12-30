# -*- coding: utf-8 -*-
r"""
DL 一条龙：接机 → 全分区备份 → 确认 → 刷 MOD 固件（safe 6 分区）→ 重启。
备份是不可跳过的强制步骤：备份不足 10 个 .bin 时，脚本拒绝进入刷入阶段。
用法：双击 第3步_DL备份并刷固件.bat
"""
import hashlib
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

import dlrescue as D  # noqa: E402

FW = os.path.join(HERE, "assets", "dl", "U10SPro_BogeNet_MOD_full.bin")
FW_MD5_PREFIX = "7a7e6635"


def log(msg, lvl="info"):
    tag = {"info": "  ", "ok": "[OK]", "err": "[!!]", "step": "[>>]"}.get(lvl, "  ")
    print("%s %s" % (tag, msg), flush=True)


def fw_check():
    if not os.path.isfile(FW):
        log("找不到固件：%s" % FW, "err")
        return False
    h = hashlib.md5()
    with open(FW, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    ok = h.hexdigest().startswith(FW_MD5_PREFIX)
    log("固件 MD5 = %s" % h.hexdigest(), "ok" if ok else "err")
    return ok


def backup_bins():
    out = D.FW_OUT
    if not os.path.isdir(out):
        return 0, out
    return len([x for x in os.listdir(out) if x.endswith(".bin")]), out


def main():
    print("=" * 58, flush=True)
    print("  中兴U10SPro_刷机包_便携版 · 第 3 步 一键备份并刷固件", flush=True)
    print("  备份为强制步骤，完成并校验后才会进入刷入阶段", flush=True)
    print("=" * 58, flush=True)

    if not fw_check():
        return 1

    n, out = backup_bins()
    if n >= 10:
        log("检测到已有完整备份（%d 个 .bin）——跳过重复备份" % n, "ok")
    else:
        print("\n[第 1 次] 设备保持断电（拔掉 USB）", flush=True)
        print("脚本进入常驻等待（最长 10 分钟）：随时短接触点 + 插 USB 即可被捕获", flush=True)
        print("（短接：镊子短接 BOOT 两触点并保持，插入 USB，等 3 秒再松开）\n", flush=True)
        t0 = time.time()
        if not D.bringup(log, wait_s=600):
            log("自举未完成 Web 确认，尝试继续（若失败请重跑本脚本）", "err")

        print("\n[>>] 自举完成，开始全分区备份（10 个分区，含 IMEI/校准）...", flush=True)
        D.backup_all(log)

        n, out = backup_bins()
        if n < 10:
            log("备份不完整（%d/10 个 .bin）——拒绝进入刷入阶段，请重跑本脚本" % n, "err")
            return 1
        log("备份完整：%d/10 个 .bin，位于 %s（用时 %.0f 秒）" % (n, out, time.time() - t0), "ok")

    st = D.scan(log)
    if not st["webfs"]:
        log("Web Failsafe 不在线——请拔插 USB 重跑本脚本（备份已在，无需再备份）", "err")
        return 1

    print("\n[!!] 即将刷写固件：只刷 6 个系统分区，保留 IMEI/校准/用户数据", flush=True)
    print("[!!] 过程中设备 USB 不断电、不拔线", flush=True)
    ans = input("确认刷入请输入大写 Y 后回车（输入其他内容=取消）：").strip()
    if ans != "Y":
        print("已取消。备份已保存好，随时可以再跑本脚本刷入。", flush=True)
        return 1

    log("开始刷写（safe 6 分区）+ 逐分区回读校验 ...", "step")
    D.flash_image(log, FW, parts=D.SAFE_PARTS, verify=True)
    log("刷写完成，重启设备 ...", "step")
    D.reboot(log)
    print("\n" + "=" * 58, flush=True)
    print("[OK] 全部完成！设备正在重启，等 1 分钟看 WiFi 和指示灯", flush=True)
    print("=" * 58, flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("\n[!!] 出错：%s" % e, flush=True)
        try:
            input("按回车键关闭窗口...")
        except EOFError:
            pass
        sys.exit(1)

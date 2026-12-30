# -*- coding: utf-8 -*-
"""
串口终端模块 —— pyserial 实现
用途：
  1. Bootrom MI_01「Serial COM」日志串口（攻关实证：Windows 枚举时会被系统进程抢开，
     重插后需第一时间抢开；打开成功即能看到 bootrom 日志）
  2. 设备调试串口 / AT 通道
单端口占用，读线程持续收包写入执行日志（kind=rx），发送支持追加回车。
"""
import threading
import time

try:
    import serial
    import serial.tools.list_ports
    HAS_SERIAL = True
except ImportError:
    HAS_SERIAL = False

BAUDS = [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1500000, 3000000]

class SerialPort:
    def __init__(self, log):
        self.log = log
        self.ser = None
        self.port = None
        self.lock = threading.Lock()
        self.rx_count = 0

    def list_ports(self):
        out = []
        if not HAS_SERIAL:
            return out
        for p in serial.tools.list_ports.comports():
            out.append({"port": p.device, "desc": p.description or "",
                        "hwid": p.hwid or ""})
        return out

    def open(self, port, baud=115200):
        if not HAS_SERIAL:
            raise RuntimeError("pyserial 未安装：pip install pyserial")
        with self.lock:
            if self.ser is not None:
                raise RuntimeError("串口 %s 已打开，请先关闭" % self.port)
            ser = serial.Serial(port, baud, timeout=0.2)
            self.ser = ser
            self.port = port
            self.rx_count = 0
        self.log("✔ 串口 %s 已打开 @ %d bps（8N1）" % (port, baud), "ok")
        threading.Thread(target=self._reader, args=(ser,), daemon=True).start()

    def _reader(self, ser):
        buf = b""
        try:
            while self.ser is ser and ser.is_open:
                chunk = ser.read(256)
                if chunk:
                    buf += chunk
                    self.rx_count += len(chunk)
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        txt = line.decode("utf-8", "replace").rstrip("\r")
                        if txt:
                            self.log("[RX] " + txt, "rx")
                    if len(buf) > 512:   # 无换行的长流也吐出来
                        self.log("[RX] " + buf.decode("utf-8", "replace"), "rx")
                        buf = b""
        except Exception as e:
            if self.ser is ser:
                self.log("串口读线程异常：%s" % e, "err")

    def send(self, data, newline=True):
        with self.lock:
            if self.ser is None:
                raise RuntimeError("串口未打开")
            payload = data.encode("utf-8") + (b"\r\n" if newline else b"")
            self.ser.write(payload)
        self.log("[TX] " + data + ("⏎" if newline else ""), "tx")

    def close(self):
        with self.lock:
            ser, self.ser = self.ser, None
            port, self.port = self.port, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
            self.log("串口 %s 已关闭（累计收 %d 字节）" % (port, self.rx_count), "info")

    def status(self):
        with self.lock:
            return {"open": self.ser is not None, "port": self.port,
                    "rx": self.rx_count}

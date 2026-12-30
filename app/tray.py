# -*- coding: utf-8 -*-
"""Windows 系统托盘（纯 ctypes，零第三方依赖）。

- 双击托盘图标：打开/唤起工具箱界面
- 右键菜单：打开界面 / 查看启动日志 / 退出服务
- 与 Web 服务的 /api/shutdown 共用同一个 shutdown 回调
"""
import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import webbrowser

user32 = ctypes.WinDLL('user32', use_last_error=True)
shell32 = ctypes.WinDLL('shell32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
# 64 位 lparam 是完整指针值，必须声明 argtypes，否则 ctypes 默认按 32 位 int 转换会溢出
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
# 修复：GetModuleHandleW / CreateWindowExW 必须声明 64 位指针类型，
# 否则 HMODULE（64位）按 32 位 int 处理 → OverflowError: int too long to convert
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                   wt.INT, wt.INT, wt.INT, wt.INT,
                                   wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND

WM_USER = 0x0400
WM_TRAY = WM_USER + 1
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_DESTROY = 0x0002
NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
IDI_APPLICATION = 32512
MF_STRING = 0
TPM_LEFTALIGN = 0
MENU_OPEN, MENU_LOG, MENU_EXIT = 1, 2, 3
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    """ctypes.wintypes 未提供 WNDCLASSW，按 Win32 定义补齐。"""
    _fields_ = [
        ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR),
    ]


_KEEP = []  # 防止回调被 GC
_TRAY_HWND = None


def quit():
    """从 Web /api/shutdown 触发，结束托盘消息循环并移除图标。"""
    global _TRAY_HWND
    if _TRAY_HWND:
        user32.PostMessageW(_TRAY_HWND, WM_DESTROY, 0, 0)


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT),
        ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128), ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256), ("uTimeout", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
    ]


def _open_log(log_path):
    try:
        os.startfile(log_path)
    except Exception:
        try:
            subprocess.Popen(["notepad.exe", log_path])
        except Exception:
            pass


def run(url, log_path, on_exit, title="中兴微超级工具箱 V2.1"):
    """进入托盘消息循环；返回 False 表示托盘不可用，调用方应降级为阻塞等待。"""
    try:
        h_icon = user32.LoadIconW(None, IDI_APPLICATION)
        wnd_class = "ZTE_SuperTool_Tray"

        def _wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                ev = lparam & 0xFFFF
                if ev == WM_LBUTTONDBLCLK:
                    webbrowser.open(url)
                elif ev == WM_RBUTTONUP:
                    menu = user32.CreatePopupMenu()
                    user32.AppendMenuW(menu, MF_STRING, MENU_OPEN, "打开工具箱界面")
                    user32.AppendMenuW(menu, MF_STRING, MENU_LOG, "查看启动日志")
                    user32.AppendMenuW(menu, MF_STRING, MENU_EXIT, "退出服务")
                    pt = wt.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    user32.SetForegroundWindow(hwnd)
                    cmd = user32.TrackPopupMenu(menu, TPM_LEFTALIGN, pt.x, pt.y, 0, hwnd, None)
                    user32.DestroyMenu(menu)
                    if cmd == MENU_OPEN:
                        webbrowser.open(url)
                    elif cmd == MENU_LOG:
                        _open_log(log_path)
                    elif cmd == MENU_EXIT:
                        on_exit()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        proc = WNDPROC(_wndproc)
        _KEEP.append(proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = proc
        wc.hInstance = kernel32.GetModuleHandleW(None)
        wc.lpszClassName = wnd_class
        if not user32.RegisterClassW(ctypes.byref(wc)):
            if ctypes.get_last_error() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                return False

        hwnd = user32.CreateWindowExW(0, wnd_class, title, 0, 0, 0, 0, 0,
                                      None, None, wc.hInstance, None)
        if not hwnd:
            return False
        global _TRAY_HWND
        _TRAY_HWND = hwnd

        nic = NOTIFYICONDATA()
        nic.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        nic.hWnd = hwnd
        nic.uID = 1
        nic.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nic.uCallbackMessage = WM_TRAY
        nic.hIcon = h_icon
        nic.szTip = title
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nic)):
            return False

        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nic))
        user32.DestroyWindow(hwnd)
        _TRAY_HWND = None
        return True
    except Exception:
        import traceback
        traceback.print_exc()
        _TRAY_HWND = None
        return False

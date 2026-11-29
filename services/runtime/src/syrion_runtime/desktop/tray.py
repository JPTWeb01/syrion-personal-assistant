"""Windows tray icon and global hotkey for the emergency stop (SECURITY §9, ADR-0016).

Plain Win32 through ``ctypes``, so no new dependency: a hidden window owns the tray icon, the hotkey
(``RegisterHotKey``) and a timer that re-reads the stop state. Everything runs on one thread, in the
window's message loop. The handlers never let an exception escape into Windows: a failure is
logged and shown as a notification instead.

The hotkey is Ctrl+Alt+Shift+S. If another program already owns it, the tray says so and keeps
running without it; it never picks another key on its own.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
import webbrowser
from collections.abc import Callable
from typing import Any, Literal

from syrion_runtime.desktop.controller import HOTKEY_LABEL, Notice, TrayController

log = logging.getLogger(__name__)


class TrayAlreadyRunningError(RuntimeError):
    """Another tray is running for this Windows session."""


class TrayUnavailableError(RuntimeError):
    """The hidden window could not be created."""


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _LRESULT = ctypes.c_ssize_t
    _UINT_PTR = ctypes.c_size_t
    _WNDPROC = ctypes.WINFUNCTYPE(
        _LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    )

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        )

    class _GUID(ctypes.Structure):
        _fields_ = (
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        )

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),  # a union with uTimeout
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", _GUID),
            ("hBalloonIcon", wintypes.HICON),
        )

    def _bind(dll: ctypes.WinDLL, name: str, restype: Any, *argtypes: Any) -> Any:
        function = getattr(dll, name)
        function.restype = restype
        function.argtypes = argtypes
        return function

    _RegisterClassExW = _bind(
        _user32, "RegisterClassExW", wintypes.ATOM, ctypes.POINTER(_WNDCLASSEXW)
    )
    _UnregisterClassW = _bind(
        _user32, "UnregisterClassW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.HINSTANCE
    )
    _CreateWindowExW = _bind(
        _user32,
        "CreateWindowExW",
        wintypes.HWND,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    )
    _DefWindowProcW = _bind(
        _user32,
        "DefWindowProcW",
        _LRESULT,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    _DestroyWindow = _bind(_user32, "DestroyWindow", wintypes.BOOL, wintypes.HWND)
    _GetMessageW = _bind(
        _user32,
        "GetMessageW",
        wintypes.BOOL,
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    )
    _TranslateMessage = _bind(
        _user32, "TranslateMessage", wintypes.BOOL, ctypes.POINTER(wintypes.MSG)
    )
    _DispatchMessageW = _bind(_user32, "DispatchMessageW", _LRESULT, ctypes.POINTER(wintypes.MSG))
    _PostQuitMessage = _bind(_user32, "PostQuitMessage", None, ctypes.c_int)
    _PostMessageW = _bind(
        _user32,
        "PostMessageW",
        wintypes.BOOL,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    _RegisterHotKey = _bind(
        _user32,
        "RegisterHotKey",
        wintypes.BOOL,
        wintypes.HWND,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
    )
    _UnregisterHotKey = _bind(
        _user32, "UnregisterHotKey", wintypes.BOOL, wintypes.HWND, ctypes.c_int
    )
    _SetTimer = _bind(
        _user32, "SetTimer", _UINT_PTR, wintypes.HWND, _UINT_PTR, wintypes.UINT, wintypes.LPVOID
    )
    _KillTimer = _bind(_user32, "KillTimer", wintypes.BOOL, wintypes.HWND, _UINT_PTR)
    _LoadIconW = _bind(_user32, "LoadIconW", wintypes.HICON, wintypes.HINSTANCE, ctypes.c_void_p)
    _CreatePopupMenu = _bind(_user32, "CreatePopupMenu", wintypes.HMENU)
    _AppendMenuW = _bind(
        _user32,
        "AppendMenuW",
        wintypes.BOOL,
        wintypes.HMENU,
        wintypes.UINT,
        _UINT_PTR,
        wintypes.LPCWSTR,
    )
    _TrackPopupMenu = _bind(
        _user32,
        "TrackPopupMenu",
        wintypes.BOOL,
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.LPVOID,
    )
    _DestroyMenu = _bind(_user32, "DestroyMenu", wintypes.BOOL, wintypes.HMENU)
    _GetCursorPos = _bind(_user32, "GetCursorPos", wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
    _SetForegroundWindow = _bind(_user32, "SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
    _RegisterWindowMessageW = _bind(
        _user32, "RegisterWindowMessageW", wintypes.UINT, wintypes.LPCWSTR
    )
    _Shell_NotifyIconW = _bind(
        _shell32,
        "Shell_NotifyIconW",
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.POINTER(_NOTIFYICONDATAW),
    )
    _GetModuleHandleW = _bind(_kernel32, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)
    _CreateMutexW = _bind(
        _kernel32, "CreateMutexW", wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR
    )
    _CloseHandle = _bind(_kernel32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)

    _WM_NULL = 0x0000
    _WM_DESTROY = 0x0002
    _WM_CLOSE = 0x0010
    _WM_TIMER = 0x0113
    _WM_HOTKEY = 0x0312
    _WM_LBUTTONUP = 0x0202
    _WM_RBUTTONUP = 0x0205
    _WM_TRAY = 0x8000 + 1  # WM_APP + 1: the tray icon's callback message
    _NIM_ADD, _NIM_MODIFY, _NIM_DELETE = 0, 1, 2
    _NIF_MESSAGE, _NIF_ICON, _NIF_TIP, _NIF_INFO = 0x1, 0x2, 0x4, 0x10
    _NIIF_WARNING, _NIIF_ERROR = 0x2, 0x3
    _MOD_ALT, _MOD_CONTROL, _MOD_SHIFT, _MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x4000
    _VK_S = 0x53
    _MF_STRING, _MF_GRAYED, _MF_SEPARATOR = 0x0, 0x1, 0x800
    _TPM_RIGHTBUTTON, _TPM_NONOTIFY, _TPM_RETURNCMD = 0x2, 0x80, 0x100
    _IDI_APPLICATION, _IDI_ERROR = 32512, 32513
    _ERROR_ALREADY_EXISTS = 183

    HOTKEY_ID = 1
    _TIMER_ID = 1
    _ICON_ID = 1
    _CMD_STOP, _CMD_OPEN, _CMD_QUIT = 1, 2, 3

    class TrayApp:
        """The tray icon, hotkey and timer. ``run`` blocks until Quit, WM_CLOSE or Ctrl+C."""

        def __init__(
            self,
            controller: TrayController,
            *,
            mutex_name: str = "Local\\SyrionTray",
            poll_ms: int = 2000,
            open_url: Callable[[str], object] = webbrowser.open,
            show_icon: bool = True,
            on_ready: Callable[[TrayApp], None] | None = None,
        ) -> None:
            self._controller = controller
            self._mutex_name = mutex_name
            self._poll_ms = poll_ms
            self._open_url = open_url
            self._on_ready = on_ready
            self._show_icon = show_icon  # False in tests: no icon or notification on the desktop
            self._quit = False
            self._icon_shown = False
            self.hotkey_registered = False
            self.hwnd: int | None = None
            self.ready = threading.Event()
            self._class_name = f"SyrionTray{id(self):x}"
            self._proc = _WNDPROC(self._window_proc)  # kept alive for as long as the window
            self._icons = {
                False: _LoadIconW(None, ctypes.c_void_p(_IDI_APPLICATION)),
                True: _LoadIconW(None, ctypes.c_void_p(_IDI_ERROR)),
            }
            self._taskbar_created = _RegisterWindowMessageW("TaskbarCreated")

        # -- outside the message loop --------------------------------------------------------

        def close(self) -> None:
            """Asks the tray to quit; safe to call from any thread."""
            if self.hwnd:
                _PostMessageW(self.hwnd, _WM_CLOSE, 0, 0)

        def run(self) -> None:
            mutex = _CreateMutexW(None, False, self._mutex_name)
            if not mutex:
                raise TrayUnavailableError(f"CreateMutexW failed ({ctypes.get_last_error()})")
            try:
                if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
                    raise TrayAlreadyRunningError
                self._run_window()
            finally:
                _CloseHandle(mutex)

        def _run_window(self) -> None:
            instance = _GetModuleHandleW(None)
            window_class = _WNDCLASSEXW()
            window_class.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            window_class.lpfnWndProc = self._proc
            window_class.hInstance = instance
            window_class.lpszClassName = self._class_name
            if not _RegisterClassExW(ctypes.byref(window_class)):
                raise TrayUnavailableError(f"RegisterClassExW failed ({ctypes.get_last_error()})")
            try:
                # A hidden top-level window (never shown), so it also hears TaskbarCreated.
                hwnd = _CreateWindowExW(
                    0, self._class_name, "Syrion", 0, 0, 0, 0, 0, None, None, instance, None
                )
                if not hwnd:
                    raise TrayUnavailableError(
                        f"CreateWindowExW failed ({ctypes.get_last_error()})"
                    )
                self.hwnd = hwnd
                self._start(hwnd)
                self._loop()
            finally:
                self.hwnd = None
                _UnregisterClassW(self._class_name, instance)

        def _start(self, hwnd: int) -> None:
            self._controller.start()
            self._add_icon(hwnd)
            modifiers = _MOD_CONTROL | _MOD_ALT | _MOD_SHIFT | _MOD_NOREPEAT
            self.hotkey_registered = bool(_RegisterHotKey(hwnd, HOTKEY_ID, modifiers, _VK_S))
            if not self.hotkey_registered:
                log.warning(
                    "tray: the hotkey %s is used by another program (error %d); "
                    "use the tray menu or `syrion stop`",
                    HOTKEY_LABEL,
                    ctypes.get_last_error(),
                )
                self._notify(
                    hwnd,
                    Notice(
                        "Syrion hotkey unavailable",
                        f"Another program uses {HOTKEY_LABEL}. Use this icon's menu to stop.",
                        error=True,
                    ),
                )
            _SetTimer(hwnd, _TIMER_ID, self._poll_ms, None)
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGINT, self._interrupt)
            log.info(
                "tray: running (hotkey %s %s)",
                HOTKEY_LABEL,
                "registered" if self.hotkey_registered else "unavailable",
            )
            self.ready.set()
            if self._on_ready:
                self._on_ready(self)

        def _interrupt(self, _signum: int, _frame: object) -> None:
            # Runs between messages, at the next timer tick at the latest.
            self._quit = True

        def _loop(self) -> None:
            message = wintypes.MSG()
            while True:
                result = _GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0:
                    return
                if result == -1:
                    raise TrayUnavailableError(f"GetMessageW failed ({ctypes.get_last_error()})")
                _TranslateMessage(ctypes.byref(message))
                _DispatchMessageW(ctypes.byref(message))

        # -- inside the message loop ---------------------------------------------------------

        def _icon_data(self, hwnd: int, flags: int) -> _NOTIFYICONDATAW:
            data = _NOTIFYICONDATAW()
            data.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            data.hWnd = hwnd
            data.uID = _ICON_ID
            data.uFlags = flags
            data.uCallbackMessage = _WM_TRAY
            data.hIcon = self._icons[self._controller.stopped]
            data.szTip = self._controller.tooltip()
            return data

        def _add_icon(self, hwnd: int) -> None:
            if not self._show_icon:
                return
            data = self._icon_data(hwnd, _NIF_MESSAGE | _NIF_ICON | _NIF_TIP)
            self._icon_shown = bool(_Shell_NotifyIconW(_NIM_ADD, ctypes.byref(data)))
            if not self._icon_shown:
                # No taskbar yet (early logon): TaskbarCreated adds it later. The hotkey works.
                log.warning("tray: the icon could not be added yet")

        def _update_icon(self, hwnd: int) -> None:
            if self._icon_shown:
                data = self._icon_data(hwnd, _NIF_ICON | _NIF_TIP)
                _Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(data))

        def _notify(self, hwnd: int, notice: Notice) -> None:
            log.warning("tray: %s: %s", notice.title, notice.text)
            if not self._icon_shown:
                return
            data = self._icon_data(hwnd, _NIF_INFO)
            data.szInfoTitle = notice.title[:63]
            data.szInfo = notice.text[:255]
            data.dwInfoFlags = _NIIF_ERROR if notice.error else _NIIF_WARNING
            _Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(data))

        def _engage(self, hwnd: int, source: Literal["tray", "hotkey"]) -> None:
            notice = self._controller.engage(source)
            self._update_icon(hwnd)
            self._notify(hwnd, notice)

        def _menu(self, hwnd: int) -> None:
            menu = _CreatePopupMenu()
            if not menu:
                return
            try:
                stopped = self._controller.stopped
                _AppendMenuW(menu, _MF_STRING | _MF_GRAYED, 0, self._controller.status_line())
                _AppendMenuW(menu, _MF_SEPARATOR, 0, None)
                stop_label = (
                    "Emergency stop is on" if stopped else f"Emergency stop\t{HOTKEY_LABEL}"
                )
                _AppendMenuW(
                    menu, _MF_STRING | (_MF_GRAYED if stopped else 0), _CMD_STOP, stop_label
                )
                open_label = "Open dashboard to resume" if stopped else "Open dashboard"
                _AppendMenuW(menu, _MF_STRING, _CMD_OPEN, open_label)
                _AppendMenuW(menu, _MF_SEPARATOR, 0, None)
                _AppendMenuW(menu, _MF_STRING, _CMD_QUIT, "Quit tray")
                point = wintypes.POINT()
                _GetCursorPos(ctypes.byref(point))
                # Without this the menu would not close when the owner clicks elsewhere.
                _SetForegroundWindow(hwnd)
                command = _TrackPopupMenu(
                    menu,
                    _TPM_RIGHTBUTTON | _TPM_NONOTIFY | _TPM_RETURNCMD,
                    point.x,
                    point.y,
                    0,
                    hwnd,
                    None,
                )
                _PostMessageW(hwnd, _WM_NULL, 0, 0)
            finally:
                _DestroyMenu(menu)
            self._command(hwnd, command)

        def _command(self, hwnd: int, command: int) -> None:
            if command == _CMD_STOP:
                self._engage(hwnd, "tray")
            elif command == _CMD_OPEN:
                self._open_url(self._controller.dashboard_url)
            elif command == _CMD_QUIT:
                _DestroyWindow(hwnd)

        def _tick(self, hwnd: int) -> None:
            if self._quit:
                _DestroyWindow(hwnd)
                return
            was_stopped, was_readable = self._controller.stopped, self._controller.readable
            notice = self._controller.refresh()
            if (was_stopped, was_readable) != (
                self._controller.stopped,
                self._controller.readable,
            ):
                self._update_icon(hwnd)
            if notice:
                self._notify(hwnd, notice)

        def _destroy(self, hwnd: int) -> None:
            _KillTimer(hwnd, _TIMER_ID)
            if self.hotkey_registered:
                _UnregisterHotKey(hwnd, HOTKEY_ID)
            if self._icon_shown:
                data = self._icon_data(hwnd, 0)
                _Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(data))
                self._icon_shown = False
            log.info("tray: stopped")
            _PostQuitMessage(0)

        def _window_proc(self, hwnd: int, message: int, wparam: int, lparam: int) -> int:
            try:
                if message == _WM_HOTKEY and wparam == HOTKEY_ID:
                    self._engage(hwnd, "hotkey")
                    return 0
                if message == _WM_TRAY and (lparam & 0xFFFF) in (_WM_LBUTTONUP, _WM_RBUTTONUP):
                    self._menu(hwnd)
                    return 0
                if message == _WM_TIMER and wparam == _TIMER_ID:
                    self._tick(hwnd)
                    return 0
                if message == self._taskbar_created and self._taskbar_created:
                    self._add_icon(hwnd)  # Explorer restarted and lost every icon
                    return 0
                if message == _WM_DESTROY:
                    self._destroy(hwnd)
                    return 0
            except Exception:
                # An exception must never unwind into Windows; the stop itself reports failures.
                log.exception("tray: error handling message 0x%04x", message)
                return 0
            result: int = _DefWindowProcW(hwnd, message, wparam, lparam)
            return result

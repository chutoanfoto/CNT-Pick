# -*- coding: utf-8 -*-
"""
CNT Pick v6.4 — Windows Explorer & Desktop Spacebar Quick Look Engine
Zero external dependencies (pure ctypes Win32 WH_KEYBOARD_LL + COM IShellWindows/IDispatch):
  - Listens for Space ONLY when Windows Explorer (CabinetWClass/ExploreWClass) or Desktop
    (Progman/WorkerW) is active AND the file list control (DirectUIHWND / SysListView32 /
    SHELLDLL_DefView / UIItemsView) holds keyboard focus.
  - NEVER steals Space while renaming a file, typing in Explorer's search bar, address bar,
    or using any other application!
  - Supports Windows 11 Multi-Tab Explorer (matches active ShellTabWindowClass via IShellBrowser).
  - Non-blocking (<0.1ms hook callback) -> zero typing lag, zero Windows hook timeout risk.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from typing import Optional, Set

from PySide6.QtCore import QObject, Signal

IS_WIN = sys.platform.startswith("win")

if IS_WIN:
    from ctypes import wintypes

    LRESULT = ctypes.c_ssize_t
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t
    ULONG_PTR = ctypes.c_size_t

    WH_KEYBOARD_LL = 13
    HC_ACTION = 0
    WM_KEYDOWN = 0x0100
    WM_SYSKEYDOWN = 0x0104
    WM_QUIT = 0x0012
    VK_SPACE = 0x20
    VK_SHIFT = 0x10
    VK_CONTROL = 0x11
    VK_MENU = 0x12
    VK_LWIN = 0x5B
    VK_RWIN = 0x5C
    LLKHF_INJECTED = 0x10

    COINIT_APARTMENTTHREADED = 0x2
    CLSCTX_LOCAL_SERVER = 0x4
    CLSCTX_INPROC_SERVER = 0x1
    DISPATCH_METHOD = 0x1
    DISPATCH_PROPERTYGET = 0x2
    LOCALE_USER_DEFAULT = 0x0400

    VT_EMPTY = 0
    VT_I4 = 3
    VT_BSTR = 8
    VT_DISPATCH = 9
    VT_I8 = 20
    VT_INT = 22
    VT_UINT = 23

    SWC_DESKTOP = 0x8
    SWFO_NEEDDISPATCH = 0x1

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_uint32),
            ("Data2", ctypes.c_uint16),
            ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, s: str) -> "GUID":
            g = cls()
            ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
            return g

    class _BRECORD(ctypes.Structure):
        _fields_ = [
            ("pvRecord", ctypes.c_void_p),
            ("pRecInfo", ctypes.c_void_p),
        ]

    class _VARIANT_UNION(ctypes.Union):
        _fields_ = [
            ("llVal", ctypes.c_longlong),
            ("lVal", ctypes.c_long),
            ("bstrVal", ctypes.c_void_p),
            ("pdispVal", ctypes.c_void_p),
            ("brecVal", _BRECORD),
        ]

    class VARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", ctypes.c_ushort),
            ("wReserved1", ctypes.c_ushort),
            ("wReserved2", ctypes.c_ushort),
            ("wReserved3", ctypes.c_ushort),
            ("val", _VARIANT_UNION),
        ]

    class DISPPARAMS(ctypes.Structure):
        _fields_ = [
            ("rgvarg", ctypes.POINTER(VARIANT)),
            ("rgdispidNamedArgs", ctypes.POINTER(ctypes.c_long)),
            ("cArgs", ctypes.c_uint),
            ("cNamedArgs", ctypes.c_uint),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    ole32 = ctypes.windll.ole32
    oleaut32 = ctypes.windll.oleaut32

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, WPARAM, LPARAM]
    user32.CallNextHookEx.restype = LRESULT
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
    user32.GetGUIThreadInfo.restype = wintypes.BOOL
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, ctypes.c_uint, ctypes.c_uint]
    user32.GetMessageW.restype = ctypes.c_int
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, ctypes.c_uint, WPARAM, LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CLSIDFromString.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(GUID)]
    ole32.CLSIDFromString.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    oleaut32.VariantInit.argtypes = [ctypes.POINTER(VARIANT)]
    oleaut32.VariantInit.restype = None
    oleaut32.VariantClear.argtypes = [ctypes.POINTER(VARIANT)]
    oleaut32.VariantClear.restype = ctypes.c_long

    _CLSID_ShellWindows = GUID.from_str("{9BA05972-F6A8-11CF-A442-00A0C90A8F39}")
    _IID_IDispatch = GUID.from_str("{00020400-0000-0000-C000-000000000046}")
    _IID_NULL = GUID()
    _IID_IServiceProvider = GUID.from_str("{6D5140C1-7436-11CE-8034-00AA006009FA}")
    _SID_STopLevelBrowser = GUID.from_str("{4C96BE40-915C-11CF-99D3-00AA004AE837}")
    _IID_IShellBrowser = GUID.from_str("{000214E2-0000-0000-C000-000000000046}")

    _EXPLORER_TOP_CLASSES = {"CabinetWClass", "ExploreWClass", "Progman", "WorkerW"}
    _EXPLORER_LIST_CLASSES = {"DirectUIHWND", "SysListView32", "SHELLDLL_DefView", "UIItemsView", "ShellTabWindowClass"}
    _EXPLORER_EDIT_CLASSES = {
        "Edit", "RichEdit20W", "RichEdit50W", "RICHEDIT60W", "RICHEDIT",
        "ComboBox", "ComboBoxEx32", "SearchEditBoxWrapperClass", "DirectUIEdit",
        "AutoSuggestDropdown", "SysTreeView32", "TravelBand", "Address Band Root",
        "Breadcrumb Parent", "ToolbarWindow32", "ReBarWindow32", "TextInputHost",
        "UniversalSearchBand", "msctls_progress32", "Button",
    }

    def _is_focus_safe_for_space_quicklook(fg_hwnd: int) -> bool:
        """
        Returns True when Windows 10/11 Explorer or Desktop focus is in the file list (NOT renaming,
        NOT typing in Search/Address bar, NOT in the left folder navigation tree).
        Compatible with Windows 11 23H2/24H2/25H2 Multi-Tab & Modern XAML Explorer!
        """
        tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if not user32.GetGUIThreadInfo(tid, ctypes.byref(gti)):
            # Modern Win11 XAML tab may host focus on an alternate thread; allow COM selection query
            return True
        f_hwnd = int(gti.hwndFocus or 0)
        if not f_hwnd:
            return True
        f_cls = _get_class_name(f_hwnd)
        if f_cls in _EXPLORER_EDIT_CLASSES or "edit" in f_cls.lower() or "search" in f_cls.lower():
            return False
        p_hwnd = int(user32.GetParent(f_hwnd) or 0)
        if p_hwnd:
            p_cls = _get_class_name(p_hwnd)
            if p_cls in _EXPLORER_EDIT_CLASSES or "search" in p_cls.lower() or "address" in p_cls.lower():
                return False
        # Explicitly allow known file list & modern Win11 XAML hosts
        if f_cls in _EXPLORER_LIST_CLASSES or "xaml" in f_cls.lower() or "inputsite" in f_cls.lower():
            return True
        # For any other non-edit Explorer child window, still verify via COM SelectedItems
        return True

    def _get_class_name(hwnd: int) -> str:
        if not hwnd:
            return ""
        buf = ctypes.create_unicode_buffer(128)
        n = user32.GetClassNameW(hwnd, buf, 128)
        return buf.value[:n] if n > 0 else ""

    def _com_vtable_fn(ptr: int, index: int, restype, *argtypes):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn_addr = vtbl[index]
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)

    def _com_release(ptr: Optional[int]) -> None:
        if ptr:
            try:
                _com_vtable_fn(ptr, 2, ctypes.c_ulong)(ptr)
            except Exception:
                pass

    def _com_qi(ptr: int, iid: GUID) -> int:
        out = ctypes.c_void_p(0)
        hr = _com_vtable_fn(ptr, 0, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
            ptr, ctypes.byref(iid), ctypes.byref(out)
        )
        return int(out.value or 0) if hr == 0 else 0

    def _disp_get_id(disp_ptr: int, name: str) -> Optional[int]:
        nm = ctypes.c_wchar_p(name)
        dispid = ctypes.c_long(0)
        fn = _com_vtable_fn(
            disp_ptr, 5, ctypes.c_long,
            ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_uint, wintypes.DWORD, ctypes.POINTER(ctypes.c_long),
        )
        hr = fn(disp_ptr, ctypes.byref(_IID_NULL), ctypes.byref(nm), 1, LOCALE_USER_DEFAULT, ctypes.byref(dispid))
        return int(dispid.value) if hr == 0 else None

    def _disp_invoke(disp_ptr: int, name: str, flags: int, args: Optional[list] = None) -> Optional[VARIANT]:
        dispid = _disp_get_id(disp_ptr, name)
        if dispid is None:
            return None
        dp = DISPPARAMS()
        v_arr = None
        if args:
            # COM IDispatch arguments are passed in REVERSE order
            n = len(args)
            v_arr = (VARIANT * n)()
            for i, val in enumerate(reversed(args)):
                oleaut32.VariantInit(ctypes.byref(v_arr[i]))
                if isinstance(val, int):
                    v_arr[i].vt = VT_I4
                    v_arr[i].val.lVal = int(val)
            dp.rgvarg = v_arr
            dp.cArgs = n
        res = VARIANT()
        oleaut32.VariantInit(ctypes.byref(res))
        fn = _com_vtable_fn(
            disp_ptr, 6, ctypes.c_long,
            ctypes.c_long, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_ushort,
            ctypes.POINTER(DISPPARAMS), ctypes.POINTER(VARIANT), ctypes.c_void_p, ctypes.c_void_p,
        )
        hr = fn(disp_ptr, dispid, ctypes.byref(_IID_NULL), LOCALE_USER_DEFAULT, flags, ctypes.byref(dp), ctypes.byref(res), None, None)
        if v_arr is not None:
            for i in range(len(v_arr)):
                oleaut32.VariantClear(ctypes.byref(v_arr[i]))
        if hr != 0:
            oleaut32.VariantClear(ctypes.byref(res))
            return None
        return res

    def _var_to_int(v: Optional[VARIANT]) -> Optional[int]:
        if v is None:
            return None
        try:
            if v.vt in (VT_I4, VT_INT, VT_UINT):
                return int(v.val.lVal)
            if v.vt == VT_I8:
                return int(v.val.llVal)
            return None
        finally:
            oleaut32.VariantClear(ctypes.byref(v))

    def _var_to_str(v: Optional[VARIANT]) -> Optional[str]:
        if v is None:
            return None
        try:
            if v.vt == VT_BSTR and v.val.bstrVal:
                return ctypes.wstring_at(v.val.bstrVal)
            return None
        finally:
            oleaut32.VariantClear(ctypes.byref(v))

    def _var_to_disp(v: Optional[VARIANT]) -> int:
        if v is None:
            return 0
        if v.vt == VT_DISPATCH and v.val.pdispVal:
            ptr = int(v.val.pdispVal)
            # Transfer ownership to caller (do NOT VariantClear here!)
            v.vt = VT_EMPTY
            return ptr
        oleaut32.VariantClear(ctypes.byref(v))
        return 0

    def _get_browser_tab_hwnd(win_disp: int) -> int:
        """For Windows 11 multi-tab Explorer, gets the HWND of this specific tab via IShellBrowser::GetWindow."""
        sp = _com_qi(win_disp, _IID_IServiceProvider)
        if not sp:
            return 0
        sb = ctypes.c_void_p(0)
        try:
            qs_fn = _com_vtable_fn(
                sp, 3, ctypes.c_long,
                ctypes.POINTER(GUID), ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
            )
            hr = qs_fn(sp, ctypes.byref(_SID_STopLevelBrowser), ctypes.byref(_IID_IShellBrowser), ctypes.byref(sb))
            if hr != 0 or not sb.value:
                return 0
            tab_hwnd = wintypes.HWND(0)
            gw_fn = _com_vtable_fn(int(sb.value), 3, ctypes.c_long, ctypes.POINTER(wintypes.HWND))
            if gw_fn(int(sb.value), ctypes.byref(tab_hwnd)) == 0:
                return int(tab_hwnd.value or 0)
            return 0
        finally:
            if sb.value:
                _com_release(int(sb.value))
            _com_release(sp)

    def _extract_selected_path_from_win_disp(win_disp: int) -> Optional[str]:
        doc = _var_to_disp(_disp_invoke(win_disp, "Document", DISPATCH_PROPERTYGET))
        if not doc:
            return None
        try:
            sel = _var_to_disp(_disp_invoke(doc, "SelectedItems", DISPATCH_METHOD | DISPATCH_PROPERTYGET))
            if not sel:
                return None
            try:
                cnt = _var_to_int(_disp_invoke(sel, "Count", DISPATCH_PROPERTYGET)) or 0
                if cnt <= 0:
                    return None
                item0 = _var_to_disp(_disp_invoke(sel, "Item", DISPATCH_METHOD, [0]))
                if not item0:
                    return None
                try:
                    return _var_to_str(_disp_invoke(item0, "Path", DISPATCH_PROPERTYGET))
                finally:
                    _com_release(item0)
            finally:
                _com_release(sel)
        finally:
            _com_release(doc)

    def get_explorer_selected_photo(fg_hwnd: int, allowed_exts: Set[str]) -> Optional[str]:
        """
        Queries the active Windows Explorer tab (or Desktop) via pure-ctypes COM IShellWindows
        and returns the full path of the currently selected photo, or None if not a photo.
        """
        if not fg_hwnd:
            return None
        cls_name = _get_class_name(fg_hwnd)
        if cls_name not in _EXPLORER_TOP_CLASSES:
            return None

        hr_init = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        did_init = hr_init in (0, 1)  # S_OK or S_FALSE
        sw_ptr = ctypes.c_void_p(0)
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(_CLSID_ShellWindows),
                None,
                CLSCTX_LOCAL_SERVER | CLSCTX_INPROC_SERVER,
                ctypes.byref(_IID_IDispatch),
                ctypes.byref(sw_ptr),
            )
            if hr != 0 or not sw_ptr.value:
                return None
            sw = int(sw_ptr.value)

            # Case 1: Desktop (Progman / WorkerW) -> IShellWindows::FindWindowSW (vtable #15)
            if cls_name in ("Progman", "WorkerW"):
                v_empty = VARIANT()
                oleaut32.VariantInit(ctypes.byref(v_empty))
                desk_hwnd = ctypes.c_long(0)
                desk_disp = ctypes.c_void_p(0)
                try:
                    fw_fn = _com_vtable_fn(
                        sw, 15, ctypes.c_long,
                        ctypes.POINTER(VARIANT), ctypes.POINTER(VARIANT),
                        ctypes.c_int, ctypes.POINTER(ctypes.c_long), ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
                    )
                    hr_d = fw_fn(
                        sw, ctypes.byref(v_empty), ctypes.byref(v_empty),
                        SWC_DESKTOP, ctypes.byref(desk_hwnd), SWFO_NEEDDISPATCH, ctypes.byref(desk_disp),
                    )
                    if hr_d == 0 and desk_disp.value:
                        try:
                            path = _extract_selected_path_from_win_disp(int(desk_disp.value))
                            if path and os.path.isfile(path) and os.path.splitext(path)[1].lower() in allowed_exts:
                                return os.path.abspath(path)
                        finally:
                            _com_release(int(desk_disp.value))
                except Exception:
                    pass
                return None

            # Case 2: File Explorer (Windows 10 single-tab OR Windows 11 multi-tab!)
            active_tab_hwnd = 0
            child_tab = int(user32.FindWindowExW(fg_hwnd, 0, "ShellTabWindowClass", None) or 0)
            while child_tab:
                if user32.IsWindowVisible(child_tab):
                    active_tab_hwnd = child_tab
                    break
                if not active_tab_hwnd:
                    active_tab_hwnd = child_tab
                child_tab = int(user32.FindWindowExW(fg_hwnd, child_tab, "ShellTabWindowClass", None) or 0)
            count = _var_to_int(_disp_invoke(sw, "Count", DISPATCH_PROPERTYGET)) or 0
            fallback_path: Optional[str] = None

            for i in range(count):
                win_d = _var_to_disp(_disp_invoke(sw, "Item", DISPATCH_METHOD, [i]))
                if not win_d:
                    continue
                try:
                    w_hwnd = _var_to_int(_disp_invoke(win_d, "HWND", DISPATCH_PROPERTYGET)) or 0
                    if w_hwnd != fg_hwnd:
                        continue
                    if active_tab_hwnd:
                        tab_h = _get_browser_tab_hwnd(win_d)
                        if tab_h == active_tab_hwnd:
                            path = _extract_selected_path_from_win_disp(win_d)
                            if path and os.path.isfile(path) and os.path.splitext(path)[1].lower() in allowed_exts:
                                return os.path.abspath(path)
                            return None
                        if fallback_path is None:
                            cand = _extract_selected_path_from_win_disp(win_d)
                            if cand and os.path.isfile(cand) and os.path.splitext(cand)[1].lower() in allowed_exts:
                                fallback_path = os.path.abspath(cand)
                    else:
                        path = _extract_selected_path_from_win_disp(win_d)
                        if path and os.path.isfile(path) and os.path.splitext(path)[1].lower() in allowed_exts:
                            return os.path.abspath(path)
                        return None
                finally:
                    _com_release(win_d)
            return fallback_path
        except Exception:
            return None
        finally:
            if sw_ptr.value:
                _com_release(int(sw_ptr.value))
            if did_init:
                ole32.CoUninitialize()

    def allow_any_foreground() -> None:
        """Called by secondary IPC launcher process so Windows 11 allows the hidden --tray instance to pop to front."""
        try:
            user32.AllowSetForegroundWindow(0xFFFFFFFF)
        except Exception:
            pass

    def force_window_to_foreground(hwnd: int) -> None:
        """
        Reliably brings a hidden/background --tray Qt window directly above Windows 11 File Explorer
        using AttachThreadInput + temporary HWND_TOPMOST pulse + SetForegroundWindow.
        """
        if not hwnd or not user32.IsWindow(hwnd):
            return
        SW_RESTORE = 9
        SW_SHOW = 5
        HWND_TOPMOST = ctypes.c_void_p(-1)
        HWND_NOTOPMOST = ctypes.c_void_p(-2)
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_SHOWWINDOW = 0x0040
        attached = False
        fg_tid = 0
        my_tid = 0
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)
            fg = int(user32.GetForegroundWindow() or 0)
            my_tid = int(kernel32.GetCurrentThreadId())
            if fg and fg != hwnd:
                fg_tid = int(user32.GetWindowThreadProcessId(fg, None) or 0)
                if fg_tid and fg_tid != my_tid:
                    attached = bool(user32.AttachThreadInput(fg_tid, my_tid, True))
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        finally:
            if attached and fg_tid and my_tid:
                try:
                    user32.AttachThreadInput(fg_tid, my_tid, False)
                except Exception:
                    pass

    def restore_foreground_window(hwnd: int) -> None:
        if hwnd and user32.IsWindow(hwnd):
            try:
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
else:
    def get_explorer_selected_photo(fg_hwnd: int, allowed_exts: Set[str]) -> Optional[str]:
        return None

    def allow_any_foreground() -> None:
        return None

    def force_window_to_foreground(hwnd: int) -> None:
        return None

    def restore_foreground_window(hwnd: int) -> None:
        return None


class ExplorerQuickLookWatcher(QObject):
    """
    Background Windows Explorer / Desktop Spacebar listener (macOS Quick Look style).
    Emits `photo_quicklook_requested(file_path, explorer_hwnd)` on the Qt main thread.
    """
    photo_quicklook_requested = Signal(str, int)

    def __init__(self, allowed_exts: Set[str], parent=None):
        super().__init__(parent)
        self._allowed_exts = set(allowed_exts)
        self._enabled = False
        self._running = False
        self._hook_tid: int = 0
        self._hook_thread: Optional[threading.Thread] = None
        self._query_thread: Optional[threading.Thread] = None
        self._query_ev = threading.Event()
        self._pending_hwnd: int = 0
        self._last_fire_ts: float = 0.0
        self._hook_proc_ref = None  # prevent GC of ctypes callback!

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not IS_WIN:
            return
        if self._enabled and not self._running:
            self.start()
        elif (not self._enabled) and self._running:
            self.stop()

    def start(self) -> None:
        if not IS_WIN or self._running:
            return
        self._running = True
        self._query_ev.clear()
        self._query_thread = threading.Thread(target=self._query_loop, name="CNTPick-QuickLookQuery", daemon=True)
        self._query_thread.start()
        self._hook_thread = threading.Thread(target=self._hook_loop, name="CNTPick-QuickLookHook", daemon=True)
        self._hook_thread.start()

    def ensure_alive(self) -> None:
        """Self-healing watchdog: restarts keyboard hook if Windows dropped it after sleep/boot."""
        if not IS_WIN or not self._enabled:
            return
        hook_dead = (self._hook_thread is None) or (not self._hook_thread.is_alive())
        query_dead = (self._query_thread is None) or (not self._query_thread.is_alive())
        if (not self._running) or hook_dead or query_dead:
            self.stop()
            self.start()

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._query_ev.set()
        if IS_WIN and self._hook_tid:
            try:
                user32.PostThreadMessageW(self._hook_tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._hook_thread and self._hook_thread.is_alive():
            self._hook_thread.join(timeout=0.5)
        self._hook_thread = None
        self._hook_tid = 0

    def _query_loop(self) -> None:
        while self._running:
            self._query_ev.wait(timeout=0.5)
            if not self._running:
                break
            if not self._query_ev.is_set():
                continue
            self._query_ev.clear()
            hwnd = self._pending_hwnd
            self._pending_hwnd = 0
            if not hwnd or not self._enabled:
                continue
            path = get_explorer_selected_photo(hwnd, self._allowed_exts)
            if path and self._running and self._enabled:
                self.photo_quicklook_requested.emit(path, hwnd)

    def _hook_loop(self) -> None:
        self._hook_tid = int(kernel32.GetCurrentThreadId())

        def _ll_callback(nCode: int, wParam: int, lParam: int) -> int:
            if nCode == HC_ACTION and self._enabled and wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                try:
                    kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if kb.vkCode == VK_SPACE and not (kb.flags & LLKHF_INJECTED):
                        # Ignore if Ctrl / Alt / Shift / Win modifier is held
                        if not any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN)):
                            now = time.monotonic()
                            if (now - self._last_fire_ts) >= 0.26:
                                fg = int(user32.GetForegroundWindow() or 0)
                                if fg and _get_class_name(fg) in _EXPLORER_TOP_CLASSES:
                                    if _is_focus_safe_for_space_quicklook(fg):
                                        self._last_fire_ts = now
                                        self._pending_hwnd = fg
                                        self._query_ev.set()
                except Exception:
                    pass
            return int(user32.CallNextHookEx(hook_handle, nCode, wParam, lParam))

        self._hook_proc_ref = HOOKPROC(_ll_callback)
        hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, None, 0)
        if not hook_handle:
            return
        try:
            msg = wintypes.MSG()
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(hook_handle)
            self._hook_proc_ref = None

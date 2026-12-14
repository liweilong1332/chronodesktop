"""Windows controls for the Chrono VSG replay window."""

import ctypes
from ctypes import wintypes as wt


ESCAPE, SPACE, LEFT, RIGHT, HOME, NODE_VIEW = 0x1B, 0x20, 0x25, 0x27, 0x24, 0x74
KEYS = (ESCAPE, SPACE, LEFT, RIGHT, HOME, NODE_VIEW, *map(ord, 'ZOHRT1234'))
WM_SIZE, WM_CANCELMODE, WM_SETFONT, WM_NCDESTROY = 0x0005, 0x001F, 0x0030, 0x0082
WM_KEYDOWN, WM_KEYUP, WM_COMMAND, WM_HSCROLL = 0x0100, 0x0101, 0x0111, 0x0114
WM_LBUTTONDOWN, WM_LBUTTONUP, WM_CAPTURECHANGED = 0x0201, 0x0202, 0x0215
ICC_BAR_CLASSES = 0x0004
WS_CHILD_VISIBLE, WS_TABSTOP = 0x50000000, 0x00010000
TBS_NOTICKS, SS_CENTERIMAGE, SS_CENTER = 0x0010, 0x0200, 0x0001
TBM_GETPOS, TBM_SETPOS, TBM_SETRANGEMAX = 0x0400, 0x0405, 0x0408
TBM_GETTHUMBRECT, TBM_GETCHANNELRECT = 0x0419, 0x041A
SW_HIDE, SW_SHOWNA = 0, 8
DEFAULT_GUI_FONT = 17


class CommonControls(ctypes.Structure):
    _fields_ = [('size', wt.DWORD), ('classes', wt.DWORD)]


def bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


class ReplayWindow:
    """Collect window input for the playback loop on the VSG thread."""

    def __init__(self, title):
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.controls = ctypes.WinDLL('comctl32', use_last_error=True)
        self.pending_keys = set()
        self.pending_row = None
        self.dragging = False
        self.slider = self.button = self.readout = None
        self.last_playing = None
        self.last_row = 0
        self.reserve_chrono_panel = False

        find_window = bind(self.user32, 'FindWindowW', wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
        self.set_text = bind(self.user32, 'SetWindowTextW', wt.BOOL, wt.HWND, wt.LPCWSTR)
        self.hwnd = find_window(None, title)
        if not self.hwnd:
            raise RuntimeError('The Chrono VSG window did not initialize')
        message = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        callback = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, *message, ctypes.c_size_t, ctypes.c_size_t)
        self.window_proc = callback(self.on_window_message)
        self.control_proc = callback(self.on_control_message)
        self.set_subclass = bind(self.controls, 'SetWindowSubclass', wt.BOOL,
                                 wt.HWND, callback, ctypes.c_size_t, ctypes.c_size_t)
        self.remove_subclass = bind(self.controls, 'RemoveWindowSubclass', wt.BOOL,
                                    wt.HWND, callback, ctypes.c_size_t)
        self.next_proc = bind(self.controls, 'DefSubclassProc', ctypes.c_ssize_t, *message)
        self.send = bind(self.user32, 'SendMessageW', ctypes.c_ssize_t, *message)
        self.attach(self.hwnd, self.window_proc)

    def attach(self, hwnd, proc):
        if not self.set_subclass(hwnd, proc, 1, 0):
            raise RuntimeError('Could not attach playback controls to the VSG window')

    def add_timeline(self, frame_count, *, reserve_chrono_panel):
        self.last_row = frame_count - 1
        self.reserve_chrono_panel = reserve_chrono_panel
        init = bind(self.controls, 'InitCommonControlsEx', wt.BOOL, ctypes.POINTER(CommonControls))
        create = bind(self.user32, 'CreateWindowExW', wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR,
                      wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                      wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p)
        self.client_rect = bind(self.user32, 'GetClientRect', wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
        self.window_dpi = bind(self.user32, 'GetDpiForWindow', wt.UINT, wt.HWND)
        self.move = bind(self.user32, 'MoveWindow', wt.BOOL, wt.HWND, *([ctypes.c_int] * 4), wt.BOOL)
        self.show = bind(self.user32, 'ShowWindow', wt.BOOL, wt.HWND, ctypes.c_int)
        enable = bind(self.user32, 'EnableWindow', wt.BOOL, wt.HWND, wt.BOOL)
        gdi = ctypes.WinDLL('gdi32', use_last_error=True)
        stock = bind(gdi, 'GetStockObject', wt.HGDIOBJ, ctypes.c_int)
        font = stock(DEFAULT_GUI_FONT)
        if not init(ctypes.byref(CommonControls(ctypes.sizeof(CommonControls), ICC_BAR_CLASSES))):
            raise RuntimeError('Could not initialize the Windows playback timeline')

        for name, kind, label, style in (
            ('button', 'BUTTON', '播放', WS_TABSTOP),
            ('readout', 'STATIC', '', SS_CENTER | SS_CENTERIMAGE),
            ('slider', 'msctls_trackbar32', '回放进度', WS_TABSTOP | TBS_NOTICKS),
        ):
            child = create(0, kind, label, WS_CHILD_VISIBLE | style, 0, 0, 1, 1,
                           self.hwnd, None, None, None)
            if not child:
                raise RuntimeError(f'Could not create the Windows {kind} playback control')
            setattr(self, name, child)
            if name != 'readout':
                self.attach(child, self.control_proc)
                enable(child, self.last_row > 0)
            self.send(child, WM_SETFONT, font, 0)
        self.send(self.slider, TBM_SETRANGEMAX, 1, self.last_row)
        self.layout()

    def layout(self):
        box = wt.RECT()
        if not self.client_rect(self.hwnd, ctypes.byref(box)) or box.right <= 0 or box.bottom <= 0:
            return
        dpi = self.window_dpi(self.hwnd) or 96

        def px(value):
            return round(value * dpi / 96)

        # Keep the toolbar between Chrono's Simulation panel and logo. The stock colorbar can
        # retain its old bottom position after a resize, so the timeline stays at the top.
        left, right = (px(250), box.right - px(136)) if self.reserve_chrono_panel else (px(12), box.right - px(12))
        top = px(6)
        if right - left < px(160):
            left, right, top = px(6), box.right - px(6), px(75)
        height, button, gap = px(28), px(60), px(4)
        caption = px(236) if right - left >= px(430) else 0
        self.move(self.button, left, top, button, height, True)
        bar_left = left + button + gap
        bar_right = right - caption - (gap if caption else 0)
        self.move(self.slider, bar_left, top, max(1, bar_right - bar_left), height, True)
        if caption:
            self.move(self.readout, right - caption, top, caption, height, True)
        self.show(self.readout, SW_SHOWNA if caption else SW_HIDE)

    def on_window_message(self, hwnd, message, key, flags, subclass_id, _):
        if message == WM_KEYDOWN and key in KEYS:
            if not (flags & (1 << 30)):
                self.pending_keys.add(key)
            return 0
        if message == WM_HSCROLL and flags == self.slider:
            self.pending_row = self.send(self.slider, TBM_GETPOS, 0, 0)
            return 0
        if message == WM_COMMAND and flags == self.button and key >> 16 == 0:
            self.pending_keys.add(SPACE)
            return 0
        if message == WM_SIZE and self.slider:
            self.layout()
        if message == WM_NCDESTROY:
            self.remove_subclass(hwnd, self.window_proc, subclass_id)
            self.hwnd = None
        return self.next_proc(hwnd, message, key, flags)

    def on_control_message(self, hwnd, message, key, flags, subclass_id, _):
        if message == WM_KEYDOWN and key in KEYS:
            return self.send(self.hwnd, message, key, flags)
        if message == WM_KEYUP and key in KEYS:
            return 0
        if message == WM_LBUTTONDOWN and hwnd == self.slider and self.last_row > 0:
            self.dragging = True
            flags = self.click_timeline(flags)
        if hwnd == self.slider and message in (WM_LBUTTONUP, WM_CAPTURECHANGED, WM_CANCELMODE):
            self.dragging = False
        if message == WM_NCDESTROY:
            self.remove_subclass(hwnd, self.control_proc, subclass_id)
        return self.next_proc(hwnd, message, key, flags)

    def click_timeline(self, coordinates):
        x = ctypes.c_short(coordinates & 0xffff).value
        y = ctypes.c_short((coordinates >> 16) & 0xffff).value
        thumb = wt.RECT()
        self.send(self.slider, TBM_GETTHUMBRECT, 0, ctypes.addressof(thumb))
        if thumb.left <= x < thumb.right and thumb.top <= y < thumb.bottom:
            self.pending_row = self.send(self.slider, TBM_GETPOS, 0, 0)
            return coordinates

        # A channel click seeks to the pointer, then hands the new thumb to Windows for dragging.
        channel = wt.RECT()
        self.send(self.slider, TBM_GETCHANNELRECT, 0, ctypes.addressof(channel))
        thumb_width = thumb.right - thumb.left
        track_start = channel.left + thumb_width // 2
        track_width = max(1, channel.right - channel.left - thumb_width)
        row = round(self.last_row * (x - track_start) / track_width)
        self.pending_row = max(0, min(self.last_row, row))
        self.send(self.slider, TBM_SETPOS, 1, self.pending_row)
        self.send(self.slider, TBM_GETTHUMBRECT, 0, ctypes.addressof(thumb))
        x = min(max(x, thumb.left), thumb.right - 1)
        y = min(max(y, thumb.top), thumb.bottom - 1)
        return ((y & 0xffff) << 16) | (x & 0xffff)

    def events(self):
        keys, row = self.pending_keys, self.pending_row
        self.pending_keys, self.pending_row = set(), None
        return keys, row

    def title(self, text):
        self.set_text(self.hwnd, text)

    def show_frame(self, row, label, playing):
        self.send(self.slider, TBM_SETPOS, 1, row)
        self.set_text(self.readout, label)
        if playing != self.last_playing:
            self.set_text(self.button, '暂停' if playing else '播放')
            self.last_playing = playing

    def close(self):
        if self.hwnd:
            for child in (self.slider, self.button):
                if child:
                    self.remove_subclass(child, self.control_proc, 1)
            self.remove_subclass(self.hwnd, self.window_proc, 1)

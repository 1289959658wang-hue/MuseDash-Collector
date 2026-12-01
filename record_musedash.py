"""Standalone 60fps Muse Dash screen + keystroke collector for contributor PCs.

Zero dependency on PyTorch, ONNXRuntime, PyYAML, or the main training repo.
Only requires Python 3.10+ and `mss` + `pillow`.

Produces `recordings/<session>/rhythm_manifest.jsonl` + `frames/*.jpg` directly
compatible with `visual_cnn.rhythm_dataset.load_rhythm_sources`.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import ctypes.wintypes as wt
import json
import queue
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    import mss
    from PIL import Image, ImageDraw
except ImportError as _imp_err:
    print(f"[collector] 缺少运行依赖 ({_imp_err})，请先双击运行「1_setup.bat」。", flush=True)
    raise SystemExit(1)

DEFAULT_ROI_16_10 = (0.08, 0.18, 0.86, 0.78)
DEFAULT_ROI_16_9 = (0.08, 0.145, 0.86, 0.811)
DEFAULT_SLOTS = ("air_0", "air_1", "ground_0", "ground_1")

VK_MAP: dict[str, int] = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): ord(str(d)) for d in range(10)},
    ";": 0xBA,
    "SEMICOLON": 0xBA,
    "[": 0xDB,
    "LBRACKET": 0xDB,
    "]": 0xDD,
    "RBRACKET": 0xDD,
    "'": 0xDE,
    "QUOTE": 0xDE,
    ",": 0xBC,
    "COMMA": 0xBC,
    ".": 0xBE,
    "PERIOD": 0xBE,
    "/": 0xBF,
    "SLASH": 0xBF,
    "SPACE": 0x20,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
}

CANONICAL_ALIAS: dict[str, str] = {
    "SEMICOLON": ";",
    "LBRACKET": "[",
    "RBRACKET": "]",
    "QUOTE": "'",
    "COMMA": ",",
    "PERIOD": ".",
    "SLASH": "/",
    "ESCAPE": "ESC",
}

VK_TO_CANONICAL: dict[int, str] = {}
for _name, _vk in VK_MAP.items():
    if _name not in CANONICAL_ALIAS:
        VK_TO_CANONICAL.setdefault(_vk, _name)


def normalize_key_name(key: str) -> str:
    up = key.strip().upper()
    canon = CANONICAL_ALIAS.get(up, up)
    if canon not in VK_MAP:
        supported = sorted(k for k in VK_MAP if k not in CANONICAL_ALIAS)
        raise ValueError(f"Unsupported key {key!r}; supported: {supported}")
    return canon


def resolve_vk(key: str) -> int:
    return VK_MAP[normalize_key_name(key)]


@dataclass
class FrameSample:
    """Matches visual_cnn.rhythm_dataset.RhythmFrameSample JSONL schema."""

    frame_id: str
    frame_path: str
    keys: list[int]
    song_session: str = "default"
    timestamp_ms: float = 0.0
    cropped_roi: bool = False
    roi_box: list[float] | None = None


def save_manifest(samples: list[FrameSample], jsonl_path: Path) -> None:
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for row in samples:
            fh.write(json.dumps(asdict(row), ensure_ascii=False) + "\n")


def roi_to_monitor_rect(monitor: dict, roi_box: tuple[float, float, float, float] | list[float] | None) -> dict:
    base_left = int(monitor["left"])
    base_top = int(monitor["top"])
    base_w = int(monitor["width"])
    base_h = int(monitor["height"])
    if roi_box is None:
        return {"left": base_left, "top": base_top, "width": base_w, "height": base_h}
    x1 = max(0, min(base_w - 1, int(round(roi_box[0] * base_w))))
    y1 = max(0, min(base_h - 1, int(round(roi_box[1] * base_h))))
    x2 = max(x1 + 1, min(base_w, int(round(roi_box[2] * base_w))))
    y2 = max(y1 + 1, min(base_h, int(round(roi_box[3] * base_h))))
    return {"left": base_left + x1, "top": base_top + y1, "width": x2 - x1, "height": y2 - y1}


def resize_letterbox(img: Image.Image, image_size: int = 224, pad_value: int = 114) -> Image.Image:
    rgb = img.convert("RGB")
    if rgb.size == (image_size, image_size):
        return rgb
    src_w, src_h = rgb.size
    scale = min(image_size / max(1, src_w), image_size / max(1, src_h))
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    resized = rgb.resize((new_w, new_h), Image.Resampling.BILINEAR)
    canvas = Image.new("RGB", (image_size, image_size), (pad_value, pad_value, pad_value))
    canvas.paste(resized, ((image_size - new_w) // 2, (image_size - new_h) // 2))
    return canvas


# --- Windows Raw Input keyboard capture + 1ms timer ---

if sys.platform == "win32":
    class _RAWINPUTDEVICELIST(ctypes.Structure):
        _fields_ = [("hDevice", wt.HANDLE), ("dwType", wt.DWORD)]

    class _RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [
            ("usUsagePage", wt.USHORT),
            ("usUsage", wt.USHORT),
            ("dwFlags", wt.DWORD),
            ("hwndTarget", wt.HWND),
        ]

    class _RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [
            ("dwType", wt.DWORD),
            ("dwSize", wt.DWORD),
            ("hDevice", wt.HANDLE),
            ("wParam", wt.WPARAM),
        ]

    class _RAWKEYBOARD(ctypes.Structure):
        _fields_ = [
            ("MakeCode", wt.USHORT),
            ("Flags", wt.USHORT),
            ("Reserved", wt.USHORT),
            ("VKey", wt.USHORT),
            ("Message", wt.UINT),
            ("ExtraInformation", wt.ULONG),
        ]

    class _RAWINPUT_DATA(ctypes.Union):
        _fields_ = [("keyboard", _RAWKEYBOARD), ("_pad", ctypes.c_byte * 24)]

    class _RAWINPUT(ctypes.Structure):
        _fields_ = [("header", _RAWINPUTHEADER), ("data", _RAWINPUT_DATA)]

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.UINT),
            ("style", wt.UINT),
            ("lpfnWndProc", ctypes.c_void_p),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE),
            ("hIcon", wt.HICON),
            ("hCursor", wt.HANDLE),
            ("hbrBackground", wt.HBRUSH),
            ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
            ("hIconSm", wt.HICON),
        ]

    _USER32 = ctypes.windll.user32
    _KERNEL32 = ctypes.windll.kernel32
    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    _KERNEL32.GetCurrentThreadId.argtypes = []
    _KERNEL32.GetCurrentThreadId.restype = wt.DWORD
    _KERNEL32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    _KERNEL32.GetModuleHandleW.restype = wt.HMODULE

    _USER32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _USER32.DefWindowProcW.restype = ctypes.c_ssize_t
    _USER32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    _USER32.RegisterClassExW.restype = wt.ATOM
    _USER32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    ]
    _USER32.CreateWindowExW.restype = wt.HWND
    _USER32.DestroyWindow.argtypes = [wt.HWND]
    _USER32.DestroyWindow.restype = wt.BOOL
    _USER32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
    _USER32.UnregisterClassW.restype = wt.BOOL
    _USER32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    _USER32.GetMessageW.restype = ctypes.c_int
    _USER32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    _USER32.TranslateMessage.restype = wt.BOOL
    _USER32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    _USER32.DispatchMessageW.restype = ctypes.c_ssize_t
    _USER32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
    _USER32.PostThreadMessageW.restype = wt.BOOL
    _USER32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(_RAWINPUTDEVICE), wt.UINT, wt.UINT]
    _USER32.RegisterRawInputDevices.restype = wt.BOOL
    _USER32.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, wt.LPVOID, ctypes.POINTER(wt.UINT), wt.UINT]
    _USER32.GetRawInputData.restype = wt.UINT

    _RIM_TYPEKEYBOARD = 1
    _RIDI_DEVICENAME = 0x20000007
    _RIDEV_INPUTSINK = 0x00000100
    _RID_INPUT = 0x10000003
    _WM_INPUT = 0x00FF
    _WM_QUIT = 0x0012
    _RI_KEY_BREAK = 0x0001
    _HWND_MESSAGE = wt.HWND(-3)


@dataclass(frozen=True)
class RawKeyboardDevice:
    index: int
    handle: int
    device_name: str


def list_physical_keyboards() -> list[RawKeyboardDevice]:
    if sys.platform != "win32":
        return []
    count = wt.UINT(0)
    elem_size = ctypes.sizeof(_RAWINPUTDEVICELIST)
    _USER32.GetRawInputDeviceList(None, ctypes.byref(count), elem_size)
    if count.value == 0:
        return []
    buf = (_RAWINPUTDEVICELIST * count.value)()
    n = _USER32.GetRawInputDeviceList(buf, ctypes.byref(count), elem_size)
    if n == 0xFFFFFFFF:
        return []

    devices: list[RawKeyboardDevice] = []
    for item in buf[:n]:
        if item.dwType != _RIM_TYPEKEYBOARD:
            continue
        char_len = wt.UINT(0)
        _USER32.GetRawInputDeviceInfoW(item.hDevice, _RIDI_DEVICENAME, None, ctypes.byref(char_len))
        name = ""
        if char_len.value > 0:
            name_buf = ctypes.create_unicode_buffer(char_len.value)
            _USER32.GetRawInputDeviceInfoW(item.hDevice, _RIDI_DEVICENAME, name_buf, ctypes.byref(char_len))
            name = name_buf.value
        devices.append(RawKeyboardDevice(index=len(devices), handle=int(item.hDevice or 0), device_name=name))
    return devices


class RawKeyboardMonitor:
    """Background WM_INPUT listener catching taps within a 16.6ms frame accurately."""

    def __init__(
        self,
        device_handle_filter: int | None = None,
        on_keydown: Callable[[str, int], None] | None = None,
    ) -> None:
        self.device_handle_filter = device_handle_filter
        self.on_keydown = on_keydown
        self._lock = threading.Lock()
        self._physical_held: dict[str, set[int]] = {}
        self._latched_presses: set[str] = set()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._stop_req = threading.Event()
        self._start_ok = False

    def start(self, timeout_s: float = 2.0) -> bool:
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._ready.clear()
        self._stop_req.clear()
        self._thread = threading.Thread(target=self._run_pump, daemon=True, name="RawKeyboardMonitor")
        self._thread.start()
        self._ready.wait(timeout=timeout_s)
        return self._start_ok

    def stop(self) -> None:
        self._stop_req.set()
        if sys.platform == "win32" and self._thread_id:
            _USER32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def consume_frame_states(self, keys: list[str]) -> list[int]:
        norm_keys = [normalize_key_name(k) for k in keys]
        with self._lock:
            out = [
                1 if (k in self._latched_presses or bool(self._physical_held.get(k))) else 0
                for k in norm_keys
            ]
            self._latched_presses.clear()
        return out

    def _handle_raw_input(self, lparam: int) -> None:
        size = wt.UINT(0)
        hdr_size = ctypes.sizeof(_RAWINPUTHEADER)
        _USER32.GetRawInputData(lparam, _RID_INPUT, None, ctypes.byref(size), hdr_size)
        if size.value == 0 or size.value > 4096:
            return
        buf = (ctypes.c_byte * size.value)()
        if _USER32.GetRawInputData(lparam, _RID_INPUT, buf, ctypes.byref(size), hdr_size) == 0xFFFFFFFF:
            return
        raw = ctypes.cast(buf, ctypes.POINTER(_RAWINPUT)).contents
        if raw.header.dwType != _RIM_TYPEKEYBOARD:
            return
        hdev = int(raw.header.hDevice or 0)
        if hdev == 0:
            return
        if self.device_handle_filter is not None and hdev != self.device_handle_filter:
            return
        canon = VK_TO_CANONICAL.get(int(raw.data.keyboard.VKey))
        if canon is None:
            return
        is_break = bool(raw.data.keyboard.Flags & _RI_KEY_BREAK)
        fire_cb = False
        with self._lock:
            holders = self._physical_held.setdefault(canon, set())
            if is_break:
                holders.discard(hdev)
            else:
                if hdev not in holders:
                    fire_cb = True
                holders.add(hdev)
                self._latched_presses.add(canon)
        if fire_cb and self.on_keydown is not None:
            self.on_keydown(canon, hdev)

    def _run_pump(self) -> None:
        self._thread_id = _KERNEL32.GetCurrentThreadId()
        hinst = _KERNEL32.GetModuleHandleW(None)
        cls_name = f"MuseCollectorRawKb_{self._thread_id}"

        @_WNDPROC
        def wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_INPUT:
                self._handle_raw_input(lparam)
                return 0
            return _USER32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = wnd_proc
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(wnd_proc, ctypes.c_void_p).value
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        if not _USER32.RegisterClassExW(ctypes.byref(wc)):
            self._start_ok = False
            self._ready.set()
            return
        hwnd = _USER32.CreateWindowExW(0, cls_name, cls_name, 0, 0, 0, 0, 0, _HWND_MESSAGE, None, hinst, None)
        if not hwnd:
            self._start_ok = False
            self._ready.set()
            return
        rid = _RAWINPUTDEVICE(usUsagePage=1, usUsage=6, dwFlags=_RIDEV_INPUTSINK, hwndTarget=hwnd)
        ok = bool(_USER32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(_RAWINPUTDEVICE)))
        self._start_ok = ok
        self._ready.set()
        if not ok:
            _USER32.DestroyWindow(hwnd)
            return

        msg = wt.MSG()
        while not self._stop_req.is_set():
            ret = _USER32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            _USER32.TranslateMessage(ctypes.byref(msg))
            _USER32.DispatchMessageW(ctypes.byref(msg))
        _USER32.DestroyWindow(hwnd)
        _USER32.UnregisterClassW(cls_name, hinst)


@contextlib.contextmanager
def high_resolution_timer(period_ms: int = 1) -> Iterator[None]:
    if sys.platform != "win32":
        yield
        return
    winmm = ctypes.windll.winmm
    rc = winmm.timeBeginPeriod(int(period_ms))
    try:
        yield
    finally:
        if rc == 0:
            winmm.timeEndPeriod(int(period_ms))


def sleep_until(deadline: float) -> None:
    rem = deadline - time.perf_counter()
    if rem > 0.002:
        time.sleep(rem - 0.0015)
    while time.perf_counter() < deadline:
        pass


def poll_key_states(keys: list[str]) -> list[int]:
    if sys.platform != "win32":
        return [0] * len(keys)
    user32 = ctypes.windll.user32
    return [1 if (user32.GetAsyncKeyState(resolve_vk(k)) & 0x8000) else 0 for k in keys]


def _save_roi_preview(
    sct: mss.MSS,
    monitor_idx: int,
    roi_box: tuple[float, float, float, float] | None,
    out_dir: Path,
) -> None:
    mon = sct.monitors[monitor_idx]
    shot = sct.grab(mon)
    full = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    out_dir.mkdir(parents=True, exist_ok=True)
    rect = roi_to_monitor_rect(mon, roi_box)
    rel_x1 = rect["left"] - int(mon["left"])
    rel_y1 = rect["top"] - int(mon["top"])
    rel_x2 = rel_x1 + rect["width"]
    rel_y2 = rel_y1 + rect["height"]

    preview = full.copy()
    draw = ImageDraw.Draw(preview)
    draw.rectangle([rel_x1, rel_y1, rel_x2 - 1, rel_y2 - 1], outline=(0, 255, 100), width=4)
    full_path = out_dir / "roi_preview_full.png"
    crop_path = out_dir / "roi_preview_crop.png"
    preview.save(full_path)
    full.crop((rel_x1, rel_y1, rel_x2, rel_y2)).save(crop_path)
    print(f"[collector] Saved ROI preview -> {full_path} & {crop_path}", flush=True)


def _infer_default_roi(monitor_idx: int, aspect_preset: str) -> tuple[float, float, float, float]:
    if aspect_preset == "16:10":
        return DEFAULT_ROI_16_10
    if aspect_preset == "16:9":
        return DEFAULT_ROI_16_9
    with mss.MSS() as sct:
        mon = sct.monitors[monitor_idx]
        ratio = float(mon["width"]) / max(1.0, float(mon["height"]))
    # 16:9 = 1.778, 16:10 = 1.60
    return DEFAULT_ROI_16_10 if ratio < 1.69 else DEFAULT_ROI_16_9


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Standalone 60fps Muse Dash Screen + Keystroke Collector")
    parser.add_argument(
        "--keys",
        nargs=4,
        default=["W", "D", ";", "["],
        metavar=("AIR_ALT", "AIR_MAIN", "GND_MAIN", "GND_ALT"),
        help="Your 4 physical keys in order: [Air-Secondary Air-Main Ground-Main Ground-Secondary]",
    )
    parser.add_argument("--fps", type=float, default=60.0)
    parser.add_argument("--monitor", type=int, default=1)
    parser.add_argument("--aspect", type=str, default="auto", choices=["auto", "16:9", "16:10"], help="Screen aspect ROI preset")
    parser.add_argument("--roi", type=float, nargs=4, default=None, metavar=("X1", "Y1", "X2", "Y2"))
    parser.add_argument("--preview-roi", action="store_true", help="Save full + cropped ROI preview PNGs and exit")
    parser.add_argument("--delay", type=float, default=0.0, help="Optional seconds to wait before preview/recording")
    parser.add_argument("--max-frames", type=int, default=18000, help="Auto-stop limit (18000 = 5 min at 60fps)")
    parser.add_argument("--save-size", type=int, default=224)
    parser.add_argument("--list-keyboards", action="store_true", help="List attached physical keyboards and exit")
    parser.add_argument("--keyboard-index", type=int, default=None)
    parser.add_argument("--pause-hotkey", type=str, default="F9")
    parser.add_argument("--stop-hotkey", type=str, default="F12")
    parser.add_argument("--start-paused", action="store_true")
    parser.add_argument("--player", type=str, default="player", help="Your nickname/ID prefix for session naming")
    parser.add_argument("--out-dir", type=Path, default=base_dir / "recordings")
    parser.add_argument("--session", type=str, default=None)
    args = parser.parse_args()

    if args.list_keyboards:
        devices = list_physical_keyboards()
        if not devices:
            print("[collector] No physical keyboards enumerated.")
        for dev in devices:
            print(f"  [{dev.index}] handle={dev.handle} name={dev.device_name}")
        return

    keys = [normalize_key_name(k) for k in args.keys]
    roi_box = tuple(float(v) for v in args.roi) if args.roi is not None else _infer_default_roi(args.monitor, args.aspect)

    if args.delay > 0.0:
        print(f"[collector] Waiting {args.delay:.1f}s before capture...", flush=True)
        time.sleep(args.delay)

    if args.preview_roi:
        with mss.MSS() as sct:
            _save_roi_preview(sct, args.monitor, roi_box, args.out_dir)  # type: ignore[arg-type]
        return

    kbd_handle: int | None = None
    if args.keyboard_index is not None:
        devices = list_physical_keyboards()
        if not (0 <= args.keyboard_index < len(devices)):
            raise SystemExit(f"Invalid --keyboard-index={args.keyboard_index}; found {len(devices)}")
        kbd_handle = devices[args.keyboard_index].handle

    session_name = args.session or f"{args.player}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    sess_dir = args.out_dir / session_name
    frames_dir = sess_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = sess_dir / "rhythm_manifest.jsonl"

    pause_hk = normalize_key_name(args.pause_hotkey) if args.pause_hotkey else ""
    stop_hk = normalize_key_name(args.stop_hotkey) if args.stop_hotkey else ""
    state = {"paused": bool(args.start_paused), "stop": False, "take": 1}

    def _on_key(canon: str, _hdev: int) -> None:
        if pause_hk and canon == pause_hk:
            state["paused"] = not state["paused"]
            if not state["paused"]:
                state["take"] += 1
            status = "PAUSED" if state["paused"] else f"REC take={state['take']}"
            print(f"\n[collector] {pause_hk} -> {status}", flush=True)
        elif stop_hk and canon == stop_hk:
            state["stop"] = True
            print(f"\n[collector] {stop_hk} -> stopping...", flush=True)

    raw_mon = RawKeyboardMonitor(device_handle_filter=kbd_handle, on_keydown=_on_key)
    raw_ok = raw_mon.start()

    period = 1.0 / max(1.0, args.fps)
    rows: list[FrameSample] = []
    t_origin = time.perf_counter()
    write_q: queue.Queue = queue.Queue(maxsize=150)
    flushed_on_pause = True

    def _writer_worker() -> None:
        while True:
            item = write_q.get()
            if item is None:
                write_q.task_done()
                break
            raw_size, bgra_bytes, out_path = item
            try:
                img = Image.frombytes("RGB", raw_size, bgra_bytes, "raw", "BGRX")
                out_img = resize_letterbox(img, args.save_size, pad_value=114)
                out_img.save(out_path, quality=90)
            finally:
                write_q.task_done()

    workers = [threading.Thread(target=_writer_worker, daemon=True, name=f"Writer-{i}") for i in range(2)]
    for w in workers:
        w.start()

    print(
        f"[collector] session={session_name} | keys={keys} -> slots={list(DEFAULT_SLOTS)} | "
        f"fps={args.fps:.0f} | roi={roi_box} | raw_input={raw_ok} | "
        f"{pause_hk}=pause/resume, {stop_hk}/Ctrl+C=stop",
        flush=True,
    )
    print(
        f"[操作说明] 当前键位 [上轨副, 上轨主, 下轨主, 下轨副] = {keys}\n"
        f"           启动默认暂停，切入 Muse Dash 开始打歌时按 {pause_hk} 开录；换歌按 {pause_hk} 暂停；结束按 {stop_hk} 保存。",
        flush=True,
    )

    try:
        with high_resolution_timer(1), mss.MSS() as sct:
            mon = sct.monitors[args.monitor]
            grab_rect = roi_to_monitor_rect(mon, roi_box)
            next_tick = time.perf_counter()
            while len(rows) < args.max_frames and not state["stop"]:
                t0 = time.perf_counter()
                if state["paused"]:
                    if raw_ok:
                        raw_mon.consume_frame_states(keys)
                    if not flushed_on_pause:
                        write_q.join()
                        save_manifest(rows, manifest_path)
                        flushed_on_pause = True
                    time.sleep(0.03)
                    next_tick = time.perf_counter()
                    continue

                flushed_on_pause = False
                try:
                    shot = sct.grab(grab_rect)
                except mss.exception.ScreenShotError:
                    time.sleep(period)
                    next_tick = time.perf_counter()
                    continue

                key_vec = raw_mon.consume_frame_states(keys) if raw_ok else poll_key_states(keys)
                idx = len(rows)
                rel_path = Path("frames") / f"{idx:06d}.jpg"
                write_q.put((shot.size, bytes(shot.bgra), sess_dir / rel_path))
                rows.append(
                    FrameSample(
                        frame_id=f"{session_name}_{idx:06d}",
                        frame_path=str(rel_path).replace("\\", "/"),
                        keys=key_vec,
                        song_session=f"{session_name}_t{state['take']}",
                        timestamp_ms=round((t0 - t_origin) * 1000.0, 2),
                        cropped_roi=True,
                        roi_box=[round(float(v), 4) for v in roi_box],
                    )
                )
                if len(rows) % 300 == 0:
                    pos_counts = [sum(r.keys[i] for r in rows[-300:]) for i in range(len(keys))]
                    actual_fps = 300.0 / max(1e-3, (rows[-1].timestamp_ms - rows[-300].timestamp_ms) / 1000.0)
                    print(
                        f"[collector] {len(rows)} frames | ~{actual_fps:.1f} fps | hits(5s)={pos_counts}",
                        flush=True,
                    )

                next_tick += period
                now = time.perf_counter()
                if next_tick < now - 2.0 * period:
                    next_tick = now
                elif next_tick > now:
                    sleep_until(next_tick)
    except KeyboardInterrupt:
        print("\n[collector] Ctrl+C received; flushing frames...", flush=True)
    finally:
        raw_mon.stop()
        write_q.join()
        for _ in workers:
            write_q.put(None)
        for w in workers:
            w.join(timeout=2.0)
        save_manifest(rows, manifest_path)
        meta = {
            "session": session_name,
            "keys": keys,
            "slots": list(DEFAULT_SLOTS),
            "roi_box": list(roi_box),
            "frames": len(rows),
        }
        (sess_dir / "collector_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(f"[collector] Done: {len(rows)} frames -> {manifest_path}", flush=True)


if __name__ == "__main__":
    main()

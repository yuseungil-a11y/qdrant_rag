"""
4.3.0: 메인 창 크기·위치·위/아래 경계 위치 - 기본값 계산, 저장 값 검사, 화면 안에 있는지 확인.

- 기본 높이는 작업 영역(작업 표시줄을 뺀 화면) 높이에 맞춰 최대한 길게. Windows는 SPI_GETWORKAREA로 주 모니터 작업
  영역을 얻고, 그 밖의 OS는 예전 방식(화면 높이 - 130)으로 어림한다. Tk 좌표와 같은 좌표계다(프로세스 DPI 인식 여부와
  관계없이 둘 다 같은 방식으로 가상화되거나 실제 픽셀이 된다).
- 창 크기에 최대값(maxsize)을 두지 않는다 - 세로로 더 큰 모니터로 옮기면 더 늘릴 수 있게.
- 저장 값(config.json "window_state")은 잘못된 형식·화면 밖이면 버리고 기본값을 쓴다(예외를 던지지 않음).
"""
from __future__ import annotations

import sys

# 예전 방식의 어림값(작업 표시줄 + 제목 표시줄): 작업 영역을 알 수 없을 때만 쓴다
FALLBACK_RESERVED = 130
MIN_W, MIN_H = 400, 300
MAX_SIDE = 20000  # 이보다 큰 값은 손상된 값으로 본다


def work_area(root=None) -> tuple[int, int, int, int]:
    """(x, y, 너비, 높이). Windows는 주 모니터 작업 영역, 그 밖은 (0, 0, 화면 너비, 화면 높이 - 130)."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
                w, h = rect.right - rect.left, rect.bottom - rect.top
                if w > 0 and h > 0:
                    return rect.left, rect.top, w, h
        except Exception:
            pass
    if root is not None:
        try:
            return 0, 0, root.winfo_screenwidth(), max(root.winfo_screenheight() - FALLBACK_RESERVED, MIN_H)
        except Exception:
            pass
    return 0, 0, 1280, 720


def default_geometry(area: tuple[int, int, int, int], want_w: int, deco_top: int, deco_border: int):
    """기본 창 (너비, 높이, x, y) - 클라이언트 크기 기준(Tk geometry). deco_top = 제목줄+메뉴줄, deco_border = 테두리.
    창 바깥 테두리(제목줄 포함)가 작업 영역 안에 들어오게 높이를 최대로 잡는다."""
    ax, ay, aw, ah = area
    w = max(min(want_w, aw - 40), MIN_W)
    h = max(ah - deco_top - deco_border, MIN_H)
    x = ax + max((aw - w) // 2, 0)
    return w, h, x, ay


def _as_int(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return int(value)
    except (ValueError, OverflowError):
        return None


def parse_state(raw) -> dict | None:
    """config의 window_state를 검사해 {"w","h","x","y","zoomed","bottom"} 또는 None(잘못됨)."""
    if not isinstance(raw, dict):
        return None
    vals = {k: _as_int(raw.get(k)) for k in ("w", "h", "x", "y")}
    if any(v is None for v in vals.values()):
        return None
    if not (MIN_W <= vals["w"] <= MAX_SIDE and MIN_H <= vals["h"] <= MAX_SIDE):
        return None
    if not (-MAX_SIDE <= vals["x"] <= MAX_SIDE and -MAX_SIDE <= vals["y"] <= MAX_SIDE):
        return None
    bottom = _as_int(raw.get("bottom"))
    vals["bottom"] = bottom if bottom is not None and 0 < bottom <= MAX_SIDE else None
    vals["zoomed"] = raw.get("zoomed") is True
    return vals


def _monitor_at(x: int, y: int):
    """Windows: 그 점이 있는 모니터의 작업 영역 (x, y, w, h), 없으면 None. 다른 OS는 판단하지 않음(""는 모름)."""
    import ctypes
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    hmon = user32.MonitorFromPoint(wintypes.POINT(x, y), 0)  # MONITOR_DEFAULTTONULL
    if not hmon:
        return None
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return None
    r = info.rcWork
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def is_visible(state: dict, monitor_at=None, screen=None) -> bool:
    """제목줄(창 위쪽)이 어느 모니터 작업 영역 안에 보이는지. monitor_at(x, y)는 시험용으로 바꿀 수 있다.
    Windows가 아니면 screen=(너비, 높이) 안에 창 위쪽이 있는지로 본다."""
    x, y, w = state["x"], state["y"], state["w"]
    points = [(x + min(60, w // 2), y + 8), (x + w - min(60, w // 2), y + 8)]
    if monitor_at is None and sys.platform == "win32":
        monitor_at = _monitor_at
    if monitor_at is not None:
        for px_, py_ in points:
            try:
                area = monitor_at(px_, py_)
            except Exception:
                area = None
            if area is not None:
                ax, ay, aw, ah = area
                if ay <= y + 8 < ay + ah:
                    return True
        return False
    sw, sh = screen or (0, 0)
    return any(0 <= px_ < sw and 0 <= py_ < sh for px_, py_ in points)


def capture_state(root, paned=None) -> dict:
    """지금 창 상태. 최대화 중이면 최대화 전(보통 크기) 크기·위치를 저장한다(wm_geometry는 최대화된 크기를 주므로
    App이 마지막 보통 상태를 따로 기억해 넘겨줄 수 있게 normal 인자를 쓰지 않고 호출 측에서 처리)."""
    state = {"w": root.winfo_width(), "h": root.winfo_height(), "x": root.winfo_x(), "y": root.winfo_y()}
    try:
        state["zoomed"] = root.state() == "zoomed"
    except Exception:
        state["zoomed"] = False
    if paned is not None:
        try:
            state["bottom"] = max(paned.winfo_height() - paned.sash_coord(0)[1], 0)
        except Exception:
            pass
    return state

import asyncio
import sys
import time


class WindowsSocketLoop(asyncio.SelectorEventLoop):
    """Socket-only service loop with sub-tick deadlines on Python 3.12."""

    def __init__(self):
        super().__init__()
        # BaseEventLoop uses this resolution to group timers due on one tick.
        self._clock_resolution = time.get_clock_info("perf_counter").resolution

    def time(self):
        return time.perf_counter()

    def run_forever(self):
        # Only request fine-grained socket waits on Windows builds where
        # timer resolution is process-scoped. Always release on loop exit.
        if sys.platform != "win32" or sys.getwindowsversion().build < 19041:
            return super().run_forever()
        import ctypes

        timer = ctypes.WinDLL("winmm.dll")
        enabled = timer.timeBeginPeriod(1) == 0
        try:
            return super().run_forever()
        finally:
            if enabled:
                timer.timeEndPeriod(1)


GATEWAY_LOOP = "app:WindowsSocketLoop" if sys.platform == "win32" else "auto"

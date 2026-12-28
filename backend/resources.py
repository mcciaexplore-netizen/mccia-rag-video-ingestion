"""One place that keeps the heavy work (speech recognition, speaker detection, embeddings) from taking over the whole computer.

  * threads(wanted): never more CPU threads than the budget. The budget is half of the logical CPUs by default
    (set MCCIA_CPU_THREADS to change it), and always at least 1, so the browser, the editor and Windows itself stay responsive.
  * lower_priority(): the process runs at "below normal" priority, so the desktop always wins against processing.
    Set MCCIA_LOW_PRIORITY=0 to turn it off.
"""
import os
import sys


def cpus():
    return os.cpu_count() or 4


def budget():
    try:
        v = int(os.getenv("MCCIA_CPU_THREADS", "0"))
    except ValueError:
        v = 0
    return max(1, v) if v > 0 else max(2, cpus() // 2)


def threads(wanted):
    return max(1, min(int(wanted), budget()))


def lower_priority():
    """Below-normal priority for this process (and the child processes it starts). Safe to call more than once."""
    if os.getenv("MCCIA_LOW_PRIORITY", "1") != "1":
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            return bool(ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000))
        os.nice(5)
        return True
    except Exception:  # noqa: BLE001 - priority is a nicety, never a reason to fail
        return False

import os
import sys
from pathlib import Path
local_deps = Path(__file__).resolve().parent / '.deps'
if local_deps.exists(): sys.path.insert(0, str(local_deps))
if sys.platform != 'win32': raise SystemExit('此程序需要 Windows 11。')
import ctypes
try:
    # Windows otherwise enlarges the entire window as a bitmap on high-DPI displays.
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except (AttributeError, OSError):
    pass
from voice_control.app import main
if __name__ == '__main__': main()

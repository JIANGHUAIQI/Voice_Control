import ctypes
import runpy
import traceback
from pathlib import Path

try:
    runpy.run_path(str(Path(__file__).with_name('main.py')), run_name='__main__')
except Exception:
    details = traceback.format_exc()
    log = Path(__file__).with_name('startup-error.log')
    try:
        log.write_text(details, encoding='utf-8')
        message = f'程序启动失败。详细信息已保存到：\n{log}'
    except OSError:
        message = '程序启动失败：\n' + details[-1500:]
    ctypes.windll.user32.MessageBoxW(None, message, '声音切换与分流', 0x10)

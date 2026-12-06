"""Receive global hotkeys on a dedicated Windows message loop."""
import ctypes as C
from ctypes import wintypes as W
from queue import Queue, Empty
from threading import Event, Thread

user32 = C.WinDLL('user32', use_last_error=True)
kernel32 = C.WinDLL('kernel32', use_last_error=True)
user32.RegisterHotKey.argtypes = [W.HWND, C.c_int, W.UINT, W.UINT]
user32.RegisterHotKey.restype = W.BOOL
user32.UnregisterHotKey.argtypes = [W.HWND, C.c_int]
user32.PeekMessageW.argtypes = [C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
user32.GetMessageW.argtypes = [C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
user32.GetMessageW.restype = C.c_int
user32.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
user32.PostThreadMessageW.restype = W.BOOL
kernel32.GetCurrentThreadId.restype = W.DWORD
WM_COMMAND = 0x8001
WM_HOTKEY = 0x0312

class GlobalHotkey:
    def __init__(self):
        self.commands = Queue()
        self.hits = Queue()
        self.ready = Event()
        self.thread = Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self.ready.wait(5): raise RuntimeError('快捷键服务启动失败')

    def _run(self):
        self.thread_id = kernel32.GetCurrentThreadId()
        msg = W.MSG()
        # Ensure the thread has a message queue before it is exposed.
        user32.PeekMessageW(C.byref(msg), None, 0, 0, 0)
        self.ready.set()
        current, current_id = None, None
        try:
            while user32.GetMessageW(C.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == current_id:
                    self.hits.put(None)
                elif msg.message == WM_COMMAND:
                    command, value, done, result = self.commands.get()
                    if command == 'stop':
                        done.set()
                        break
                    try:
                        if command == 'suspend':
                            if current_id is not None: user32.UnregisterHotKey(None, current_id)
                            current, current_id = None, None
                        elif value != current:
                            new_id = 2 if current_id == 1 else 1
                            if not user32.RegisterHotKey(None, new_id, *value):
                                raise OSError('快捷键已被占用或不可用')
                            if current_id is not None: user32.UnregisterHotKey(None, current_id)
                            current, current_id = value, new_id
                        result.append(None)
                    except Exception as e:
                        result.append(e)
                    finally:
                        done.set()
        finally:
            if current_id is not None: user32.UnregisterHotKey(None, current_id)

    def _command(self, name, value=None):
        done, result = Event(), []
        self.commands.put((name, value, done, result))
        if not user32.PostThreadMessageW(self.thread_id, WM_COMMAND, 0, 0):
            raise OSError('无法向快捷键服务发送请求')
        if not done.wait(5): raise RuntimeError('快捷键服务没有响应')
        if result and result[0] is not None: raise result[0]

    def register(self, mods, vk): self._command('register', (mods, vk))
    def suspend(self): self._command('suspend')
    def close(self):
        if self.thread.is_alive():
            self._command('stop')
            self.thread.join(5)

    def consume(self):
        count = 0
        while True:
            try: self.hits.get_nowait(); count += 1
            except Empty: return count

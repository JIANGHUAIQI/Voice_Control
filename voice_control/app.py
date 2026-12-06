import ctypes as C
from ctypes import wintypes as W
import os
import sys
import tkinter as tk
from tkinter import ttk, messagebox
import threading
import pystray
from PIL import Image, ImageDraw
from . import audio
from .state import Router
from .hotkey import GlobalHotkey
from . import icons

def parse_hotkey(text):
    parts = [p.strip().upper() for p in text.split('+')]
    if len(parts) < 2 or len(set(parts)) != len(parts): raise ValueError('格式示例：Ctrl+Alt+F9')
    mods = {'ALT': 1, 'CTRL': 2, 'SHIFT': 4, 'WIN': 8}
    if any(p not in mods for p in parts[:-1]): raise ValueError('修饰键只支持 Ctrl、Alt、Shift、Win')
    key = parts[-1]
    if len(key) == 1 and key in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789': vk = ord(key)
    elif key.startswith('F') and key[1:].isdigit() and 1 <= int(key[1:]) <= 24: vk = 0x70 + int(key[1:]) - 1
    else: raise ValueError('按键支持字母、数字或 F1–F24')
    return sum(mods[p] for p in parts[:-1]) | 0x4000, vk

def next_device(devices, current):
    if len(devices) < 2:
        raise ValueError('需要至少两个可用的播放设备才能切换。')
    ids = [device[0] for device in devices]
    return ids[(ids.index(current) + 1) % len(ids)] if current in ids else ids[0]

def hotkey_from_event(event):
    vk = event.keycode
    if vk in (0x10, 0x11, 0x12, 0x5b, 0x5c, 0xa0, 0xa1, 0xa2, 0xa3, 0xa4, 0xa5):
        return None
    if 0x41 <= vk <= 0x5a or 0x30 <= vk <= 0x39:
        key = chr(vk)
    elif 0x70 <= vk <= 0x87:
        key = f'F{vk - 0x70 + 1}'
    else:
        raise ValueError('请使用字母、数字或 F1–F24。')
    state = event.state
    parts = []
    if state & 0x4: parts.append('Ctrl')
    if state & 0x20000 or C.windll.user32.GetAsyncKeyState(0x12) & 0x8000: parts.append('Alt')
    if state & 0x1: parts.append('Shift')
    if any(C.windll.user32.GetAsyncKeyState(v) & 0x8000 for v in (0x5b, 0x5c)): parts.append('Win')
    if not parts: raise ValueError('请同时按住 Ctrl、Alt、Shift 或 Win。')
    return '+'.join(parts + [key])

class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title('声音切换与分流')
        self.dpi_scale = self.root.winfo_fpixels('1i') / 96
        self.root.geometry(f'{round(760 * self.dpi_scale)}x{round(445 * self.dpi_scale)}')
        self.root.minsize(round(700 * self.dpi_scale), round(415 * self.dpi_scale))
        self.root.protocol('WM_DELETE_WINDOW', self.quit)
        audio.policy = audio.AppPolicy()
        self.router = Router(audio)
        self.hotkey_service = GlobalHotkey()
        self.hotkey_error = ''
        self.capturing_hotkey = False
        self.device_list = []
        self.pending_volumes = {}
        self.volume_timers = {}
        self.apps = []
        self.app_preferences = {}
        self.icon_cache = {}
        self.drag = None
        self.selected_output = None
        self.status = tk.StringVar(value='正在读取音频设备…')
        self.switch_notice = tk.StringVar()
        self.switch_generation = 0
        self.hotkey = tk.StringVar(value=self.router.config.get('hotkey', 'Ctrl+Alt+F9'))
        self.build()
        self.register_hotkey(initial=True)
        self.tray = self.create_tray()
        threading.Thread(target=self.tray.run, daemon=True).start()
        self.refresh()
        self.tick()
        self.poll_hotkey()
        self.root.after(10000, self.update_apps)

    def build(self):
        outer = ttk.Frame(self.root, padding=10); outer.pack(fill='both', expand=True)
        box = ttk.Frame(outer, padding=(4, 4)); box.pack(fill='x')
        self.default_label = tk.StringVar()
        ttk.Label(box, textvariable=self.default_label).grid(row=0, column=0, columnspan=2, sticky='w')
        ttk.Button(box, text='切换播放设备', command=self.switch).grid(row=0, column=2, padx=(12, 0), sticky='w')
        ttk.Label(box, text='快捷键').grid(row=1, column=0, sticky='w', pady=(4, 0))
        self.hotkey_entry = ttk.Entry(box, textvariable=self.hotkey, width=24, state='readonly', takefocus=True)
        self.hotkey_entry.grid(row=1, column=1, sticky='w', padx=8, pady=(4, 0))
        self.hotkey_entry.bind('<FocusIn>', self.start_capture)
        self.hotkey_entry.bind('<FocusOut>', self.end_capture)
        self.hotkey_entry.bind('<KeyPress>', self.capture_hotkey)
        volume_box = ttk.LabelFrame(outer, text='设备音量', padding=6); volume_box.pack(fill='x', pady=(5, 0))
        canvas = tk.Canvas(volume_box, height=round(72 * self.dpi_scale), highlightthickness=0)
        scrollbar = ttk.Scrollbar(volume_box, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y'); canvas.pack(side='left', fill='both', expand=True)
        self.volume_rows = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=self.volume_rows, anchor='nw')
        self.volume_rows.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(window, width=e.width))
        routes = ttk.LabelFrame(outer, text='应用输出', padding=6); routes.pack(fill='both', expand=True, pady=(6, 4))
        panels = ttk.Frame(routes); panels.pack(fill='both', expand=True)
        panels.columnconfigure((0, 1), weight=1, uniform='output'); panels.rowconfigure(1, weight=1)
        self.left_title = tk.StringVar(value='当前默认设备')
        ttk.Label(panels, textvariable=self.left_title).grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.device_combo = ttk.Combobox(panels, state='readonly')
        self.device_combo.grid(row=0, column=1, sticky='ew', padx=(6, 0))
        self.device_combo.bind('<<ComboboxSelected>>', self.output_selected)
        self.left_canvas, self.left_items = self.make_app_panel(panels, 0)
        self.right_canvas, self.right_items = self.make_app_panel(panels, 1)
        self.panel_note = tk.StringVar()
        note = ttk.Label(routes, textvariable=self.panel_note, wraplength=round(700 * self.dpi_scale))
        refresh = ttk.Button(routes, text='刷新设备和应用', command=self.refresh)
        refresh.pack(anchor='e', pady=(3, 0))
        self.panel_note.trace_add('write', lambda *_: self.show_when_needed(note, self.panel_note, before=refresh))
        footer = ttk.Frame(outer); footer.pack(anchor='e', pady=(2, 0))
        ttk.Button(footer, text='收起到托盘', command=self.hide).pack(side='left')
        status = ttk.Label(outer, textvariable=self.status, wraplength=round(700 * self.dpi_scale), foreground='#8b4000')
        notice = ttk.Label(outer, textvariable=self.switch_notice, wraplength=round(700 * self.dpi_scale), foreground='#8b4000')
        self.status.trace_add('write', lambda *_: self.show_when_needed(status, self.status, before=footer))
        self.switch_notice.trace_add('write', lambda *_: self.show_when_needed(notice, self.switch_notice, before=footer))

    @staticmethod
    def show_when_needed(widget, variable, before):
        if variable.get():
            if not widget.winfo_manager(): widget.pack(anchor='w', fill='x', before=before)
        else:
            widget.pack_forget()

    def create_tray(self):
        img = Image.new('RGB', (64,64), '#2767a8'); d=ImageDraw.Draw(img)
        d.polygon([(12,25),(23,25),(35,15),(35,49),(23,39),(12,39)], fill='white')
        d.arc((28,14,54,50), -60, 60, fill='white', width=4)
        return pystray.Icon('VoiceControl', img, '声音切换与分流', pystray.Menu(
            pystray.MenuItem('打开', lambda *_: self.root.after(0, self.show), default=True),
            pystray.MenuItem('切换默认输出', lambda *_: self.root.after(0, self.switch)),
            pystray.MenuItem('退出并恢复', lambda *_: self.root.after(0, self.quit))))

    def hide(self): self.root.withdraw()
    def show(self): self.root.deiconify(); self.root.lift()

    def register_hotkey(self, initial=False):
        try:
            mods, vk = parse_hotkey(self.hotkey.get())
            self.hotkey_service.register(mods, vk)
            self.hotkey_error = ''
            return True
        except Exception as e:
            if initial:
                self.hotkey_error = '快捷键注册失败：' + str(e)
                self.status.set(self.hotkey_error)
            else: messagebox.showerror('快捷键', str(e))
            return False

    def start_capture(self, event=None):
        try:
            self.hotkey_service.suspend()
            self.hotkey_service.consume()
            self.capturing_hotkey = True
            self.status.set('请按下新的组合键；按 Esc 取消。')
        except Exception as e:
            self.status.set('无法录制快捷键：' + str(e))

    def end_capture(self, event=None):
        if not self.capturing_hotkey: return
        self.capturing_hotkey = False
        self.hotkey.set(self.router.config.get('hotkey', 'Ctrl+Alt+F9'))
        self.register_hotkey(initial=True)

    def capture_hotkey(self, event):
        if not self.capturing_hotkey: return 'break'
        if event.keysym == 'Escape':
            self.root.focus_set()
            return 'break'
        old = self.router.config.get('hotkey', 'Ctrl+Alt+F9')
        try:
            value = hotkey_from_event(event)
            if value is None: return 'break'
            self.hotkey_service.register(*parse_hotkey(value))
            self.hotkey.set(value)
            self.router.config['hotkey'] = value
            self.router.save()
            self.hotkey_error = ''
            self.capturing_hotkey = False
            self.root.focus_set()
            self.status.set('快捷键已保存：' + value)
        except Exception as e:
            self.router.config['hotkey'] = old
            self.hotkey.set(old)
            try: self.hotkey_service.suspend()
            except Exception: pass
            self.status.set('快捷键设置失败：' + str(e) + '；请重试或按 Esc 取消。')
        return 'break'

    def selected_device(self, combo):
        i = combo.current()
        return self.output_choices[i][0] if 0 <= i < len(self.output_choices) else None

    def make_app_panel(self, parent, column):
        frame = ttk.Frame(parent, relief='solid', borderwidth=1)
        frame.grid(row=1, column=column, sticky='nsew', padx=(0, 6) if column == 0 else (6, 0), pady=(5, 0))
        canvas = tk.Canvas(frame, highlightthickness=0, background='#f7f9fc', height=round(105 * self.dpi_scale))
        bar = ttk.Scrollbar(frame, orient='vertical', command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y'); canvas.pack(side='left', fill='both', expand=True)
        items = ttk.Frame(canvas)
        item_id = canvas.create_window((0, 0), window=items, anchor='nw')
        items.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(item_id, width=e.width))
        return canvas, items

    def output_selected(self, event=None):
        self.selected_output = self.selected_device(self.device_combo)
        self.render_rules()

    def update_output_choices(self):
        current = self.current_output
        self.output_choices = [(id, name) for id, name in self.device_list if id != current]
        known = {id for id, _ in self.output_choices} | {current}
        for rule in self.router.config['rules'].values():
            if rule['device'] not in known:
                self.output_choices.append((rule['device'], rule.get('name', '未知设备') + '（未连接）'))
                known.add(rule['device'])
        self.device_combo['values'] = [f'{name}  [{id[-9:-1]}]' for id, name in self.output_choices]
        ids = [id for id, _ in self.output_choices]
        if self.selected_output not in ids:
            self.selected_output = ids[0] if ids else None
        if self.selected_output in ids: self.device_combo.current(ids.index(self.selected_output))
        else: self.device_combo.set('没有其他可用设备')

    def refresh(self):
        try:
            self.device_list = audio.devices(); self.apps = audio.sessions()
            current = audio.default_device()
            self.current_output = current
            self.update_output_choices()
            self.render_volumes()
            self.default_label.set('当前默认输出：' + next((name for id,name in self.device_list if id == current), current))
            self.load_app_preferences()
            self.render_rules()
        except Exception as e: self.status.set('刷新失败：' + str(e))

    def render_volumes(self):
        for device_id in list(self.pending_volumes): self.flush_volume(device_id)
        audio.clear_volume_endpoints()
        for child in self.volume_rows.winfo_children(): child.destroy()
        if not self.device_list:
            ttk.Label(self.volume_rows, text='没有可用的播放设备').pack(anchor='w')
            return
        for device_id, name in self.device_list:
            row = ttk.Frame(self.volume_rows); row.pack(fill='x', pady=2)
            ttk.Label(row, text=name, width=32).pack(side='left')
            try:
                value, muted = audio.device_volume(device_id)
                value_var = tk.StringVar(value=str(value))
                scale = ttk.Scale(row, from_=0, to=100)
                scale.set(value)
                scale.configure(command=lambda v, did=device_id, var=value_var: self.change_volume(did, v, var))
                scale.pack(side='left', fill='x', expand=True, padx=8)
                scale.bind('<ButtonRelease-1>', lambda e, did=device_id: self.flush_volume(did))
                entry = ttk.Entry(row, textvariable=value_var, width=4, justify='right')
                entry.pack(side='left')
                entry.bind('<Return>', lambda e, did=device_id, var=value_var, s=scale: self.commit_volume(did, var, s))
                entry.bind('<FocusOut>', lambda e, did=device_id, var=value_var, s=scale: self.commit_volume(did, var, s))
                mute = tk.BooleanVar(value=muted)
                ttk.Checkbutton(row, text='静音', variable=mute, command=lambda did=device_id, var=mute: self.change_mute(did, var)).pack(side='left', padx=(8, 0))
            except Exception as e:
                ttk.Label(row, text='音量不可用：' + str(e)).pack(side='left')

    def change_volume(self, device_id, value, variable):
        percent = round(float(value))
        variable.set(str(percent))
        self.pending_volumes[device_id] = percent
        if device_id not in self.volume_timers:
            self.volume_timers[device_id] = self.root.after(40, lambda: self.flush_volume(device_id))

    def flush_volume(self, device_id):
        timer = self.volume_timers.pop(device_id, None)
        if timer is not None: self.root.after_cancel(timer)
        percent = self.pending_volumes.pop(device_id, None)
        if percent is None: return
        try:
            audio.set_device_volume(device_id, percent)
        except Exception as e: self.status.set('音量调整失败：' + str(e))

    def commit_volume(self, device_id, variable, scale):
        try:
            text = variable.get().strip()
            if not text.isdecimal() or not 0 <= int(text) <= 100:
                raise ValueError('请输入 0 到 100 的整数。')
            percent = int(text)
            self.change_volume(device_id, percent, variable)
            scale.set(percent)
            self.flush_volume(device_id)
        except ValueError as e:
            variable.set(str(round(scale.get())))
            self.status.set(str(e))
        return 'break'

    def change_mute(self, device_id, variable):
        try: audio.set_device_mute(device_id, variable.get())
        except Exception as e:
            variable.set(not variable.get())
            self.status.set('静音设置失败：' + str(e))

    def render_rules(self):
        for frame in (self.left_items, self.right_items):
            for child in frame.winfo_children(): child.destroy()
        current_name = dict(self.device_list).get(self.current_output, '未连接')
        self.left_title.set('默认设备：' + current_name)
        rules = self.router.config['rules']
        apps = {path: name for path, name in self.apps}
        for path in rules: apps.setdefault(path, os.path.basename(path))
        left, right, elsewhere = [], [], 0
        for path, name in sorted(apps.items(), key=lambda x: x[1].lower()):
            rule = rules.get(path)
            pref = self.app_preferences.get(path, 'unknown')
            destination = rule['device'] if rule else pref
            item = (path, name, rule is not None, path not in dict(self.apps), pref)
            if destination == self.selected_output and destination is not None:
                right.append(item)
            elif destination is None or destination == self.current_output or destination == 'unknown':
                left.append(item)
            else:
                elsewhere += 1
        for frame, items, side in ((self.left_items, left, 'left'), (self.right_items, right, 'right')):
            if not items:
                ttk.Label(frame, text='暂无应用').grid(row=0, column=0, padx=12, pady=18, sticky='w')
            for i, item in enumerate(items): self.app_tile(frame, item, side, i)
        self.panel_note.set('还有 %d 个应用位于其他设备，可在右侧选择查看。' % elsewhere if elsewhere else '')

    def load_app_preferences(self):
        self.app_preferences = {}
        processes = {}
        for path, _, pid in audio.session_processes():
            processes.setdefault(os.path.normcase(path), []).append(pid)
        for path, _ in self.apps:
            self.app_preferences[path] = 'unknown'
            for pid in processes.get(os.path.normcase(path), []):
                try:
                    raw = audio.policy.get(pid, 1) or audio.policy.get(pid, 0)
                    if raw and raw.startswith(audio.PREFIX) and raw.endswith(audio.SUFFIX):
                        raw = raw[len(audio.PREFIX):-len(audio.SUFFIX)]
                    self.app_preferences[path] = raw
                    break
                except Exception:
                    continue

    def app_tile(self, parent, item, side, index):
        path, name, managed, missing, pref = item
        tile = tk.Frame(parent, bg='#f7f9fc', cursor='hand2', padx=5, pady=5)
        tile.grid(row=index // 5, column=index % 5, sticky='n', padx=5, pady=4)
        if path not in self.icon_cache: self.icon_cache[path] = icons.photo(path, round(40 * self.dpi_scale))
        icon = tk.Label(tile, image=self.icon_cache[path], bg='#f7f9fc', cursor='hand2')
        icon.pack()
        for widget in (tile, *tile.winfo_children()):
            widget.bind('<ButtonPress-1>', lambda e, p=path, s=side: self.drag_start(e, p, s))
            widget.bind('<B1-Motion>', self.drag_move)
            widget.bind('<ButtonRelease-1>', self.drag_end)

    def drag_start(self, event, path, side):
        self.drag = {'path': path, 'side': side, 'x': event.x_root, 'y': event.y_root, 'ghost': None, 'position_job': None}

    def drag_move(self, event):
        if not self.drag: return
        if not self.drag['ghost'] and abs(event.x_root - self.drag['x']) + abs(event.y_root - self.drag['y']) > 6:
            ghost = tk.Toplevel(self.root); ghost.overrideredirect(True)
            tk.Label(ghost, image=self.icon_cache[self.drag['path']], bg='#e4f1ff', relief='solid', borderwidth=1).pack()
            self.drag['ghost'] = ghost
        if self.drag['ghost']:
            self.drag['position'] = (event.x_root + 12, event.y_root + 12)
            if self.drag['position_job'] is None:
                self.drag['position_job'] = self.root.after_idle(self.position_drag)

    def position_drag(self):
        if self.drag and self.drag['ghost']:
            self.drag['position_job'] = None
            x, y = self.drag['position']
            self.drag['ghost'].geometry(f'+{x}+{y}')

    def drag_end(self, event):
        drag, self.drag = self.drag, None
        if not drag or not drag['ghost']: return
        if drag['position_job'] is not None: self.root.after_cancel(drag['position_job'])
        drag['ghost'].destroy()
        target = self.root.winfo_containing(event.x_root, event.y_root)
        side = None
        while target is not None:
            if target == self.left_canvas: side = 'left'; break
            if target == self.right_canvas: side = 'right'; break
            target = target.master
        if not side or side == drag['side']: return
        self.move_app(drag['path'], side)

    def move_app(self, path, side):
        rules = self.router.config['rules']
        try:
            if side == 'left':
                if path not in rules:
                    raise ValueError('这是 Windows 中原有的应用输出设置，请在 Windows 音量合成器中修改。')
                restored = self.router.restore(path)
                del rules[path]; self.router.save()
                self.status.set('已恢复应用原有输出设置。' if restored else '已移除规则，等待应用启动后恢复原设置。')
            else:
                device = self.selected_output
                if device not in dict(self.device_list): raise ValueError('请选择已连接的输出设备。')
                if path in self.router.journal and not self.router.restore(path): raise ValueError('应用原设置尚未恢复，请先启动并播放声音。')
                rules[path] = {'device': device, 'name': dict(self.device_list)[device]}
                self.router.save()
                applied = self.router.apply(path, device)
                self.status.set('已保存应用输出设备。' if applied else '规则已保存，等待应用播放声音。')
            self.load_app_preferences()
            self.render_rules()
        except Exception as e: messagebox.showerror('应用输出设置', str(e))

    def switch(self):
        try:
            devices = audio.devices()
            available = dict(devices)
            previous = audio.default_device()
            target = next_device(devices, previous)
            audio.set_default(target); self.default_label.set('当前默认输出：' + available[target]); self.status.set('已切换默认输出：' + available[target])
            self.current_output = target
            self.update_output_choices()
            self.render_rules()
            self.switch_generation += 1
            generation = self.switch_generation
            self.switch_notice.set('正在检查应用是否跟随新设备…')
            self.root.after(2000, lambda: self.check_switch(previous, target, generation))
        except Exception as e: self.status.set('切换失败：' + str(e))

    def check_switch(self, previous, target, generation):
        if generation != self.switch_generation:
            return
        try:
            if audio.default_device() != target:
                self.switch_notice.set('系统默认输出已再次改变，请检查设备。')
                return
            apps = audio.active_default_apps_on_device(previous)
            if apps:
                self.switch_notice.set('系统默认设备已切换，但这些应用仍在原设备播放：' + '、'.join(apps) + '。应用可能需要较长时间重新连接。')
            else:
                self.switch_notice.set('')
        except Exception as e:
            self.switch_notice.set('无法检查应用播放设备：' + str(e))

    def poll_hotkey(self):
        hits = self.hotkey_service.consume()
        if not self.capturing_hotkey:
            for _ in range(hits): self.switch()
        self.root.after(100, self.poll_hotkey)

    def tick(self, schedule=True):
        try:
            if not self.drag:
                errors = self.router.reconcile()
                if self.hotkey_error: errors.insert(0, self.hotkey_error)
                self.status.set('；'.join(errors))
        except Exception as e: self.status.set('音频检查失败：' + str(e))
        if schedule: self.root.after(5000, self.tick)

    def update_apps(self):
        try:
            if not self.drag:
                apps = audio.sessions()
                current = audio.default_device()
                if apps != self.apps or current != self.current_output:
                    self.apps = apps
                    self.current_output = current
                    self.update_output_choices()
                    self.default_label.set('当前默认输出：' + dict(self.device_list).get(current, current))
                    self.load_app_preferences()
                    self.render_rules()
        except Exception as e:
            self.status.set('无法刷新应用：' + str(e))
        self.root.after(10000, self.update_apps)

    def quit(self):
        for device_id in list(self.pending_volumes): self.flush_volume(device_id)
        errors = self.router.close()
        if errors: messagebox.showwarning('部分设置等待恢复', '恢复记录已保存，下次运行工具后会继续尝试：\n' + '\n'.join(errors))
        self.hotkey_service.close()
        self.tray.stop(); audio.policy.close(); self.root.destroy()

def main():
    kernel = C.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [C.c_void_p, W.BOOL, W.LPCWSTR]
    kernel.CreateMutexW.restype = W.HANDLE
    kernel.CloseHandle.argtypes = [W.HANDLE]
    mutex = kernel.CreateMutexW(None, True, 'Local\\VoiceControlSingleInstance')
    if C.get_last_error() == 183:
        messagebox.showinfo('声音切换与分流', '程序已经在运行，请检查系统托盘。'); return
    try: App().root.mainloop()
    except Exception as e:
        messagebox.showerror('启动失败', str(e)); raise
    finally:
        if mutex: kernel.CloseHandle(mutex)

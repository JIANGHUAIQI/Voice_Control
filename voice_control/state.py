import json
import os
from pathlib import Path

ROOT = Path(os.environ.get('VOICE_CONTROL_DATA', Path(__file__).resolve().parent.parent / 'data'))
ROOT.mkdir(parents=True, exist_ok=True)

def read(name, default):
    path = ROOT / name
    if not path.exists(): return default
    try:
        with path.open(encoding='utf-8') as f: return json.load(f)
    except (OSError, ValueError) as e:
        raise RuntimeError(f'无法读取 {path}：{e}') from e

def write(name, data):
    path = ROOT / name
    tmp = path.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

class Router:
    def __init__(self, audio):
        self.audio = audio
        self.config = read('config.json', {'rules': {}, 'hotkey': 'Ctrl+Alt+F9', 'switch_devices': []})
        self.journal = read('recovery.json', {})
        self.active = set()

    def save(self): write('config.json', self.config)
    def save_journal(self): write('recovery.json', self.journal)

    def identify(self, path):
        last_error = None
        for process in self.audio.processes(path):
            try:
                pid = process['pid']
                values = {str(r): self.audio.policy.get(pid, r) for r in (0, 1)}
                return pid, values
            except Exception as e:
                last_error = e
        if last_error: raise last_error
        return None, None

    def restore(self, path):
        entry = self.journal.get(path)
        if not entry: return True
        pid, current_values = self.identify(path)
        if pid is None: return False
        for role in ('0', '1'):
            current = current_values[role]
            # Do not overwrite a preference changed by the user while running.
            if current == entry['applied']:
                self.audio.policy.set_raw(pid, int(role), entry['original'][role])
        del self.journal[path]
        self.save_journal()
        self.active.discard(path)
        return True

    def recover(self):
        errors = []
        for path in list(self.journal):
            if path in self.active: continue
            try:
                if not self.restore(path): errors.append(os.path.basename(path) + '：等待程序启动以恢复原设置')
            except Exception as e: errors.append(os.path.basename(path) + '：恢复失败：' + str(e))
        return errors

    def apply(self, path, device):
        pid, original = self.identify(path)
        if pid is None: return False
        if path not in self.journal:
            self.journal[path] = {'original': original, 'applied': self.audio.PREFIX + device + self.audio.SUFFIX}
            self.save_journal()  # Record before changing Windows settings.
        elif path not in self.active:
            raise RuntimeError('原设置尚未恢复')
        entry = self.journal[path]
        target = self.audio.PREFIX + device + self.audio.SUFFIX
        # Restore old target first when changing a rule, then record the new target.
        if entry['applied'] != target:
            self.restore(path)
            return self.apply(path, device)
        self.active.add(path)
        for role in (0, 1):
            if self.audio.policy.get(pid, role) != target:
                self.audio.policy.set_raw(pid, role, target)
        return True

    def reconcile(self):
        errors = self.recover()
        available = {d[0] for d in self.audio.devices()}
        for path, rule in self.config['rules'].items():
            if path in self.journal and path not in self.active: continue
            if rule['device'] not in available:
                errors.append(os.path.basename(path) + '：目标设备未连接')
                continue
            try: self.apply(path, rule['device'])
            except Exception as e: errors.append(os.path.basename(path) + '：' + str(e))
        return errors

    def close(self):
        errors = []
        for path in list(self.journal):
            try:
                if not self.restore(path): errors.append(os.path.basename(path) + '：等待程序再次启动后恢复')
            except Exception as e: errors.append(os.path.basename(path) + '：' + str(e))
        return errors

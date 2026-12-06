import ctypes as C
from ctypes import wintypes as W
import os
import psutil
import comtypes
from comtypes import GUID
from pycaw.pycaw import AudioUtilities
from pycaw.api.audiopolicy import IAudioSessionControl2
from pycaw.utils import AudioSession
from pycaw.constants import ERole, CLSID_CPolicyConfigClient
from pycaw.api.policyconfig import IPolicyConfig
from pycaw.api.endpointvolume import IAudioEndpointVolume

combase = C.WinDLL('combase', use_last_error=True)
combase.WindowsCreateString.argtypes = [W.LPCWSTR, W.UINT, C.POINTER(C.c_void_p)]
combase.WindowsCreateString.restype = C.c_long
combase.WindowsDeleteString.argtypes = [C.c_void_p]
combase.WindowsGetStringRawBuffer.argtypes = [C.c_void_p, C.POINTER(W.UINT)]
combase.WindowsGetStringRawBuffer.restype = W.LPCWSTR
combase.RoGetActivationFactory.argtypes = [C.c_void_p, C.POINTER(GUID), C.POINTER(C.c_void_p)]
combase.RoGetActivationFactory.restype = C.c_long
PREFIX = '\\\\?\\SWD#MMDEVAPI#'
SUFFIX = '#{e6327cad-dcec-4949-ae8a-991e976a79d2}'

def check(hr):
    if hr < 0:
        raise OSError('Windows 音频接口错误 0x%08X' % (hr & 0xffffffff))

def hstring(value):
    result = C.c_void_p()
    check(combase.WindowsCreateString(value, len(value), C.byref(result)))
    return result

class AppPolicy:
    def __init__(self):
        name = hstring('Windows.Media.Internal.AudioPolicyConfig')
        iid = GUID('{ab3d4648-e242-459f-b02f-541c70306324}')
        self.ptr = C.c_void_p()
        try:
            check(combase.RoGetActivationFactory(name, C.byref(iid), C.byref(self.ptr)))
        finally:
            combase.WindowsDeleteString(name)
        table = C.cast(self.ptr, C.POINTER(C.POINTER(C.c_void_p))).contents
        proto = C.WINFUNCTYPE(C.c_long, C.c_void_p, W.UINT, C.c_int, C.c_int, C.c_void_p)
        self._set = proto(table[25])
        self._get = C.WINFUNCTYPE(C.c_long, C.c_void_p, W.UINT, C.c_int, C.c_int, C.POINTER(C.c_void_p))(table[26])
        self._release = C.WINFUNCTYPE(W.ULONG, C.c_void_p)(table[2])

    def get(self, pid, role):
        value = C.c_void_p()
        hr = self._get(self.ptr, pid, 0, role, C.byref(value))
        # HRESULT_FROM_WIN32(ERROR_NOT_FOUND) means no explicit preference.
        if hr & 0xffffffff == 0x80070490:
            return None
        check(hr)
        try:
            result = combase.WindowsGetStringRawBuffer(value, None) if value else None
            return result or None
        finally:
            if value: combase.WindowsDeleteString(value)

    def set_raw(self, pid, role, value):
        s = hstring(value) if value else C.c_void_p()
        try:
            check(self._set(self.ptr, pid, 0, role, s))
        finally:
            if s: combase.WindowsDeleteString(s)

    def set_device(self, pid, role, device):
        self.set_raw(pid, role, PREFIX + device + SUFFIX if device else None)

    def close(self):
        if self.ptr:
            self._release(self.ptr)
            self.ptr = None

def devices():
    return sorted([(d.id, d.FriendlyName or d.id) for d in AudioUtilities.GetAllDevices(0, 1)], key=lambda d: (d[1].casefold(), d[0]))

_volume_endpoints = {}

def clear_volume_endpoints():
    _volume_endpoints.clear()

def volume_endpoint(device_id):
    if device_id not in _volume_endpoints:
        device = AudioUtilities.GetDeviceEnumerator().GetDevice(device_id)
        interface = device.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
        _volume_endpoints[device_id] = interface.QueryInterface(IAudioEndpointVolume)
    return _volume_endpoints[device_id]

def device_volume(device_id):
    endpoint = volume_endpoint(device_id)
    return round(endpoint.GetMasterVolumeLevelScalar() * 100), bool(endpoint.GetMute())

def set_device_volume(device_id, percent):
    try:
        volume_endpoint(device_id).SetMasterVolumeLevelScalar(max(0, min(100, percent)) / 100, None)
    except Exception:
        _volume_endpoints.pop(device_id, None)
        raise

def set_device_mute(device_id, muted):
    try:
        volume_endpoint(device_id).SetMute(bool(muted), None)
    except Exception:
        _volume_endpoints.pop(device_id, None)
        raise

def default_device():
    return AudioUtilities.GetDeviceEnumerator().GetDefaultAudioEndpoint(0, 1).GetId()

def set_default(device):
    # comtypes returns None for a successful HRESULT-only method; pycaw's
    # SetDefaultDevice incorrectly treats that return value as a failure.
    enumerator = AudioUtilities.GetDeviceEnumerator()
    roles = (ERole.eConsole, ERole.eMultimedia)
    previous = {role: enumerator.GetDefaultAudioEndpoint(0, role.value).GetId() for role in roles}
    policy = comtypes.CoCreateInstance(CLSID_CPolicyConfigClient, IPolicyConfig, comtypes.CLSCTX_ALL)
    changed = []
    try:
        for role in roles:
            policy.SetDefaultEndpoint(device, role.value)
            changed.append(role)
        for role in roles:
            if enumerator.GetDefaultAudioEndpoint(0, role.value).GetId() != device:
                raise OSError(f'Windows 没有更新默认输出（{role.name}）')
    except Exception as exc:
        failures = []
        for role in reversed(changed):
            try:
                policy.SetDefaultEndpoint(previous[role], role.value)
            except Exception as rollback_error:
                failures.append(f'{role.name}: {rollback_error}')
        if failures:
            raise OSError(f'切换失败：{exc}；恢复原设备失败：{", ".join(failures)}') from exc
        raise

def session_processes():
    found = {}
    for d in AudioUtilities.GetAllDevices(0, 1):
        try:
            enum = d.AudioSessionManager.GetSessionEnumerator()
            for i in range(enum.GetCount()):
                try:
                    s = AudioSession(enum.GetSession(i).QueryInterface(IAudioSessionControl2))
                    p = s.Process
                    if p:
                        path = p.exe()
                        found[(os.path.normcase(path), p.pid)] = (path, p.name(), p.pid)
                except (OSError, psutil.Error):
                    continue
        except Exception:
            continue
    return list(found.values())

def sessions():
    found = {}
    for path, name, _ in session_processes():
        found[os.path.normcase(path)] = (path, name)
    return sorted(found.values(), key=lambda x: x[1].lower())

def active_default_apps_on_device(device_id):
    """Return active applications still using a device without an explicit route."""
    names = set()
    for device in AudioUtilities.GetAllDevices(0, 1):
        if device.id != device_id:
            continue
        enumerator = device.AudioSessionManager.GetSessionEnumerator()
        for i in range(enumerator.GetCount()):
            try:
                session = AudioSession(enumerator.GetSession(i).QueryInterface(IAudioSessionControl2))
                process = session.Process
                if process and session.State == 1 and all(policy.get(session.ProcessId, role) is None for role in (0, 1)):
                    names.add(process.name())
            except (OSError, psutil.Error):
                continue
    return sorted(names, key=str.lower)

def processes(path):
    key = os.path.normcase(path)
    for session_path, _, pid in session_processes():
        try:
            if os.path.normcase(session_path) == key:
                yield {'pid': pid}
        except (psutil.Error, OSError):
            continue

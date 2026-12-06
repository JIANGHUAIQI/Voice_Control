"""Load executable icons using the Windows shell, with a safe fallback."""
import ctypes as C
from ctypes import wintypes as W
from PIL import Image, ImageDraw, ImageTk
from comtypes import GUID

class SHFILEINFO(C.Structure):
    _fields_ = [('hIcon', W.HICON), ('iIcon', C.c_int), ('dwAttributes', W.DWORD),
                ('szDisplayName', W.WCHAR * 260), ('szTypeName', W.WCHAR * 80)]

class BITMAPINFOHEADER(C.Structure):
    _fields_ = [('biSize', W.DWORD), ('biWidth', W.LONG), ('biHeight', W.LONG),
                ('biPlanes', W.WORD), ('biBitCount', W.WORD), ('biCompression', W.DWORD),
                ('biSizeImage', W.DWORD), ('biXPelsPerMeter', W.LONG), ('biYPelsPerMeter', W.LONG),
                ('biClrUsed', W.DWORD), ('biClrImportant', W.DWORD)]

class BITMAPINFO(C.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', W.DWORD * 3)]

shell = C.WinDLL('shell32', use_last_error=True)
user = C.WinDLL('user32', use_last_error=True)
gdi = C.WinDLL('gdi32', use_last_error=True)
shell.SHGetFileInfoW.argtypes = [W.LPCWSTR, W.DWORD, C.POINTER(SHFILEINFO), W.UINT, W.UINT]
shell.SHGetFileInfoW.restype = C.c_size_t
shell.SHGetImageList.argtypes = [C.c_int, C.POINTER(GUID), C.POINTER(C.c_void_p)]
shell.SHGetImageList.restype = C.c_long
user.DestroyIcon.argtypes = [W.HICON]
user.GetDC.argtypes = [W.HWND]; user.GetDC.restype = W.HDC
user.ReleaseDC.argtypes = [W.HWND, W.HDC]
user.DrawIconEx.argtypes = [W.HDC, C.c_int, C.c_int, W.HICON, C.c_int, C.c_int, W.UINT, W.HBRUSH, W.UINT]
gdi.CreateCompatibleDC.argtypes = [W.HDC]; gdi.CreateCompatibleDC.restype = W.HDC
gdi.CreateDIBSection.argtypes = [W.HDC, C.POINTER(BITMAPINFO), W.UINT, C.POINTER(C.c_void_p), W.HANDLE, W.DWORD]
gdi.CreateDIBSection.restype = W.HBITMAP
gdi.SelectObject.argtypes = [W.HDC, W.HANDLE]; gdi.SelectObject.restype = W.HANDLE
gdi.DeleteObject.argtypes = [W.HANDLE]
gdi.DeleteDC.argtypes = [W.HDC]

def jumbo_icon(path):
    info = SHFILEINFO()
    if not shell.SHGetFileInfoW(path, 0, C.byref(info), C.sizeof(info), 0x4000):
        raise OSError('无法读取系统图标索引')
    iid = GUID('{46EB5926-582E-4017-9FDF-E8998DAA0950}')
    image_list = C.c_void_p()
    hr = shell.SHGetImageList(4, C.byref(iid), C.byref(image_list))
    if hr < 0 or not image_list.value: raise OSError('无法读取高分辨率图标列表')
    table = C.cast(image_list, C.POINTER(C.POINTER(C.c_void_p))).contents
    get_icon = C.WINFUNCTYPE(C.c_long, C.c_void_p, C.c_int, W.UINT, C.POINTER(W.HICON))(table[10])
    release = C.WINFUNCTYPE(W.ULONG, C.c_void_p)(table[2])
    try:
        icon = W.HICON()
        hr = get_icon(image_list, info.iIcon, 1, C.byref(icon))
        if hr < 0 or not icon: raise OSError('无法读取高分辨率图标')
        return icon
    finally:
        release(image_list)

def icon_image(path, size=40):
    try:
        icon = jumbo_icon(path)
    except OSError:
        info = SHFILEINFO()
        if not shell.SHGetFileInfoW(path, 0, C.byref(info), C.sizeof(info), 0x100):
            raise OSError('无法读取图标')
        icon = info.hIcon
    screen = dc = bitmap = old = None
    try:
        screen = user.GetDC(None); dc = gdi.CreateCompatibleDC(screen)
        header = BITMAPINFOHEADER(C.sizeof(BITMAPINFOHEADER), size, -size, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = C.c_void_p()
        bitmap = gdi.CreateDIBSection(dc, C.byref(BITMAPINFO(header)), 0, C.byref(bits), None, 0)
        if not bitmap or not bits: raise OSError('无法创建图标画布')
        old = gdi.SelectObject(dc, bitmap)
        C.memset(bits, 0, size * size * 4)
        if not user.DrawIconEx(dc, 0, 0, icon, size, size, 0, None, 3): raise OSError('无法绘制图标')
        data = C.string_at(bits, size * size * 4)
        image = Image.frombytes('RGBA', (size, size), data, 'raw', 'BGRA')
        if not image.getchannel('A').getbbox(): raise OSError('图标透明')
        return image
    finally:
        if old and dc: gdi.SelectObject(dc, old)
        if bitmap: gdi.DeleteObject(bitmap)
        if dc: gdi.DeleteDC(dc)
        if screen: user.ReleaseDC(None, screen)
        if icon: user.DestroyIcon(icon)

def photo(path, size=40):
    try: image = icon_image(path, size)
    except Exception:
        image = Image.new('RGBA', (40, 40), (57, 114, 165, 255))
        draw = ImageDraw.Draw(image); draw.rounded_rectangle((7, 7, 33, 33), radius=4, outline='white', width=2)
        draw.polygon([(17, 12), (17, 28), (28, 20)], fill='white')
        if size != 40: image = image.resize((size, size), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(image)

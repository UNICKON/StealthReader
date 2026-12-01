"""Real Win32 hit testing: a floating panel keeps its wheel events during peek."""
import ctypes
import sys
import time
from pathlib import Path
from types import SimpleNamespace, MethodType

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'libs'), str(root)]
import main as reader

app = reader.QApplication([])
panel = reader.QDialog()
panel.setWindowFlag(reader.Qt.WindowStaysOnTopHint)
panel.resize(400, 300)
table = reader.QTableWidget(100, 2, panel)
layout = reader.QVBoxLayout(panel)
layout.addWidget(table)
panel.show()
for _ in range(10):
    app.processEvents(); time.sleep(.02)

emitted = []
owner = SimpleNamespace(peek_mode=True, peek_wheel_captured=True,
                        _wheel_panel_handles=(int(panel.winId()),),
                        peek_wheel_signal=SimpleNamespace(emit=emitted.append))
owner.peek_wheel_over_panel = MethodType(reader.StealthReader.peek_wheel_over_panel, owner)
left, top, right, bottom = reader.window_rect(int(panel.winId()))
x, y = (left + right) // 2, (top + bottom) // 2
assert owner.peek_wheel_over_panel(x, y), 'Win32 must recognize a panel child as part of the dialog'

real_api = reader._user32
reader._user32 = SimpleNamespace(CallNextHookEx=lambda *args: 42)
hook = reader.GlobalInputHook(owner)
info = reader._MSLLHOOKSTRUCT()
info.pt = reader._POINT(x, y)
info.mouseData = ctypes.c_uint32((-120 & 0xffff) << 16).value
pointer = ctypes.addressof(info)
assert hook._on_mouse(0, reader.WM_MOUSEWHEEL, pointer) == 42
assert not emitted, 'wheel over a panel must not move the book'
owner._wheel_panel_handles = ()
assert hook._on_mouse(0, reader.WM_MOUSEWHEEL, pointer) == 1
assert emitted == [-120], 'peek continues capturing wheel outside panels'
owner.is_settings_open = True
assert hook._on_mouse(0, reader.WM_MOUSEWHEEL, pointer) == 42
assert emitted == [-120]
reader._user32 = real_api
panel.close()
print('PASS: panel child hit testing, wheel passthrough, settings and normal peek capture')

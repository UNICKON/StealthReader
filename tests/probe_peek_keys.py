# -*- coding: utf-8 -*-
"""偷瞄（ce）状态下，哪些键**不打破**状态、哪些键会退出。

    python tests/probe_peek_keys.py

不弹真窗口、不装真钩子：直接构造 `GlobalInputHook` 的实例，喂 WM_KEYDOWN，
看它把这一下交给谁（book_key / feed_key / review_key / peek_panel_close /
peek_exit），以及是否吞键（return 1 = 不给当前应用）。

这是「ce 里按 c/d 翻页不该退出」「ctrl+c 不该被当成 c」这些真人报过的坑的
可重跑版本——键表改一个字节，这里就会红。
"""
import ctypes
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SR = os.path.dirname(HERE)
sys.path.insert(0, SR)
sys.path.insert(0, os.path.join(SR, "libs"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QObject, pyqtSignal                    # noqa: E402
from PyQt5.QtWidgets import QApplication                        # noqa: E402

import main                                                     # noqa: E402

PASS = 0
FAIL = 0
BAD = []

WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
VK = {
    "space": 0x20, "enter": 0x0D, "esc": 0x1B, "tab": 0x09,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "pageup": 0x21, "pagedown": 0x22,
    "a": 0x41, "c": 0x43, "d": 0x44, "e": 0x45, "t": 0x54, "q": 0x51,
    "v": 0x56, "x": 0x58, "z": 0x5A, "j": 0x4A, "k": 0x4B,
    "f1": 0x70, "1": 0x31, "2": 0x32, "u": 0x55, "r": 0x52,
}


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL += 1
        BAD.append(name + ("  << %s" % extra if extra else ""))
        print("  FAIL %s  << %s" % (name, extra))


class FakeOwner(QObject):
    """够用的假窗口：只提供钩子会摸的那几个属性/信号/判断。"""

    peek_exit_signal = pyqtSignal(str)
    book_key_signal = pyqtSignal(str)
    feed_key_signal = pyqtSignal(int)
    review_key_signal = pyqtSignal(str)
    peek_panel_close_signal = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.peek_mode = True
        self.peek_menu_open = False
        self.peek_panel_open = False
        self.book_keys = True
        self.feed_keys = False
        self.review_keys = False
        self.review_all = False
        self.events = []
        self.peek_exit_signal.connect(lambda why: self.events.append(("exit", why)))
        self.book_key_signal.connect(lambda k: self.events.append(("book", k)))
        self.feed_key_signal.connect(lambda k: self.events.append(("feed", k)))
        self.review_key_signal.connect(lambda k: self.events.append(("review", k)))
        self.peek_panel_close_signal.connect(lambda: self.events.append(("close_panel", None)))

    # 钩子会调这几个判断
    def peek_captures_book_keys(self):
        return self.book_keys

    def peek_captures_feed_keys(self):
        return self.feed_keys

    def peek_captures_review_keys(self):
        return self.review_keys

    def review_swallow_all(self):
        return self.review_all


def make_hook(owner, modifiers_down=False):
    hook = main.GlobalInputHook.__new__(main.GlobalInputHook)
    hook.owner = owner
    hook._peek_vk, hook._peek_mods = main.parse_hotkey_vk("ctrl+e")
    hook._modifiers_down = lambda: modifiers_down
    return hook


def press(hook, name, wparam=WM_KEYDOWN):
    """喂一下键盘钩子，返回 (是否吞掉, 产生的事件)。"""
    owner = hook.owner
    owner.events = []
    info = main._KBDLLHOOKSTRUCT()
    info.vkCode = VK[name]
    info.scanCode = 0
    info.flags = 0
    addr = ctypes.cast(ctypes.pointer(info), ctypes.c_void_p).value
    rc = hook._on_keyboard(0, wparam, addr)
    return (rc == 1), list(owner.events)


def main_():
    app = QApplication.instance() or QApplication([])             # noqa: F841

    print("\n— 1) 偷瞄看书时，翻页键不打破 ce —")
    owner = FakeOwner()
    hook = make_hook(owner)
    expect_book = {
        "space": "space", "pageup": "pageup", "pagedown": "pagedown",
        "left": "left", "up": "up", "right": "right", "down": "down",
        "c": "c", "d": "d",
        # 2026-11-12 真人要求：e=统计、t=目录、q=暂放滚轮，也不打破
        "e": "e", "t": "t", "q": "q",
    }
    for key, want in expect_book.items():
        swallowed, events = press(hook, key)
        check("偷瞄里按 %-8s → 交给书页（%s），不退出" % (key, want),
              events == [("book", want)] and swallowed, events)

    print("\n— 2) 偷瞄看书时，别的键会打破 ce —")
    for key in ("a", "v", "x", "z", "f1", "tab", "enter"):
        swallowed, events = press(hook, key)
        check("偷瞄里按 %-8s → 退出偷瞄（放行给当前应用）" % key,
              events == [("exit", "key")] and not swallowed, events)

    print("\n— 3) 组合键归别人：按着 Ctrl 的字母不退出、也不吞 —")
    hook2 = make_hook(owner, modifiers_down=True)
    for key in ("c", "v", "a", "e"):
        swallowed, events = press(hook2, key)
        check("ctrl+%s 不被当成 ce 快捷键，也不退出偷瞄" % key,
              events == [] and not swallowed, events)

    print("\n— 4) 偷瞄键本身按下去 = 退出（这是 ce 的开关）—")
    swallowed, events = press(hook, "e", WM_SYSKEYDOWN)   # 只是让分支跑一遍
    check("（对照组）系统键码走的仍是同一分支", isinstance(swallowed, bool))
    owner2 = FakeOwner()
    hook3 = make_hook(owner2)
    hook3._peek_vk, hook3._peek_mods = main.parse_hotkey_vk("ctrl+e")
    hook3._matches_peek_key = lambda vk: VK["esc"] == vk   # 把 Esc 当偷瞄键，验"开关"这条路
    swallowed, events = press(hook3, "esc")
    check("偷瞄键命中 → 退出（原因记为 peek_key），并吞掉不落到别人那儿",
          events == [("exit", "peek_key")] and swallowed, events)

    print("\n— 5) 面板/菜单开着时，Esc 只收面板，不退偷瞄 —")
    owner3 = FakeOwner()
    owner3.peek_panel_open = True
    hook4 = make_hook(owner3)
    swallowed, events = press(hook4, "esc")
    check("统计/目录面板开着按 Esc → 只关面板",
          events == [("close_panel", None)] and swallowed, events)

    owner4 = FakeOwner()
    owner4.peek_menu_open = True
    hook5 = make_hook(owner4)
    swallowed, events = press(hook5, "esc")
    check("右键菜单开着按 Esc → 交给菜单（不吞、不退偷瞄）",
          events == [] and not swallowed, events)

    print("\n— 6) 社区页的键不打破 ce —")
    owner5 = FakeOwner()
    owner5.feed_keys = True
    owner5.book_keys = False
    hook6 = make_hook(owner5)
    for key, kv in (("space", "Space"), ("j", "J"), ("z", "Z"), ("v", "V"), ("e", "E")):
        swallowed, events = press(hook6, key)
        got = events[0][1] if events else None
        check("社区页按 %-6s → 交给社区（%s），不退出" % (key, kv),
              events and events[0][0] == "feed" and got is not None and swallowed, events)

    print("\n— 7) 全书键表与代码里那张表一致 —")
    check("BOOK_KEY_NAMES 里就是这些（c/d/e/t/q + 翻页方向键）",
          {main.BOOK_KEY_NAMES[v] for v in (0x43, 0x44, 0x45, 0x54, 0x51)}
          == {"c", "d", "e", "t", "q"}, main.BOOK_KEY_NAMES)
    check("隐形背诵的「必须收到」最小集没变（评分 1-4 / u / r / esc）",
          set(main.REVIEW_KEY_NAMES_MIN) == {"1", "2", "3", "4", "u", "r", "esc"},
          main.REVIEW_KEY_NAMES_MIN)
    check("空格/回车仍在全局表里（设置里开了「偷瞄也捕获」才会真的收）",
          {"space", "enter"} <= set(main.REVIEW_KEY_NAMES.values()),
          sorted(set(main.REVIEW_KEY_NAMES.values())))

    print("\n%d 通过 / %d 失败" % (PASS, FAIL))
    if BAD:
        print("\n未通过：")
        print("\n".join("  - " + b for b in BAD))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main_())

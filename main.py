import sys
import os

# 开发态：PyQt5 / keyboard 解包在 libs/，不依赖启动器设置 PYTHONPATH，
# 必须放在 import keyboard 之前。冻结成 exe 后依赖已打进包内，跳过。
if not getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "libs"))

import json
import hashlib
import re
import posixpath
import queue
import zipfile
import threading
import subprocess
import shutil
import time
import keyboard
import ctypes
import traceback
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import unquote
from PyQt5.QtWidgets import (QApplication, QWidget, QVBoxLayout, QMenu,
                             QAction, QDialog, QFormLayout, QLineEdit, QSlider,
                             QSpinBox, QDoubleSpinBox, QPushButton, QSystemTrayIcon, QStyle,
                             QColorDialog, QCheckBox, QHBoxLayout,
                             QFrame, QTextEdit, QShortcut, QListWidget,
                             QListWidgetItem, QLabel, QFontComboBox, QComboBox, QSizePolicy, QFileDialog,
                             QInputDialog, QMessageBox, QToolTip, QTabWidget, QScrollArea,
                             QStackedWidget, QGridLayout, QGraphicsOpacityEffect,
                             QStyledItemDelegate, QStyleOptionViewItem,
                             QTableWidget, QTableWidgetItem, QHeaderView, QProgressBar)
from PyQt5.QtCore import (Qt, QPoint, QRect, QPointF, QSize, pyqtSignal, QObject,
                          QThread, QTimer, QEvent, QUrl)
from PyQt5.QtGui import (QFont, QColor, QCursor, QKeySequence, QPainter, QPen,
                         QFontMetrics, QTextCursor, QTextBlockFormat, QWheelEvent,
                         QPixmap, QIcon, QPainterPath, QTextCharFormat, QPalette,
                         QFontDatabase)

# 隐形背诵：AnkiConnect 客户端。缺文件也不能让整个阅读器起不来，所以单独兜一层。
try:
    from anki_client import (AnkiClient, AnkiError, AnkiUnavailable, AnkiNotReviewing,
                             AnkiBusy, AnkiNeedsKey, AnkiCommandError, INSTALL_HINT)
    ANKI_CLIENT_OK = True
except Exception as _anki_import_err:      # pragma: no cover
    ANKI_CLIENT_OK = False
    INSTALL_HINT = "隐形背诵需要 anki_client.py（本目录下），当前加载失败。"
    class AnkiError(Exception): pass
    class AnkiUnavailable(AnkiError): pass
    class AnkiNotReviewing(AnkiError): pass
    class AnkiBusy(AnkiError): pass
    class AnkiNeedsKey(AnkiError): pass
    class AnkiCommandError(AnkiError): pass
    AnkiClient = None

# 阅读统计：日账 / 书账 / 会话表 → 时长、速度、连续天数、热力图（纯标准库，不碰 Qt）。
# 这是本仓库自己的文件，缺了就是装错了——直接 import，出问题在启动日志里一眼看得见。
import reading_stats

# 云端同步（Cloudflare Worker + R2）：纯标准库的引擎，界面这边只做接线。
# 缺文件 / 导入失败都不许影响阅读器本身——同步是锦上添花。
try:
    import sync_engine as syncer
    SYNC_OK = True
    SYNC_IMPORT_HINT = ""
except Exception as _sync_import_err:      # pragma: no cover
    syncer = None
    SYNC_OK = False
    SYNC_IMPORT_HINT = "云端同步需要 sync_engine.py（本目录下），当前加载失败：%s" % (_sync_import_err,)

# 社区统一流：数据模型 / 来源适配器 / HTML 渲染（纯标准库）。缺文件也不该让阅读器起不来。
try:
    import feed as feed_mod
    import feed_net
    FEED_OK = True
    FEED_IMPORT_HINT = ""
except Exception as _feed_import_err:      # pragma: no cover
    FEED_OK = False
    feed_mod = None
    feed_net = None
    FEED_IMPORT_HINT = f"社区统一流需要 feed.py（本目录下），当前加载失败：{_feed_import_err}"

# 启用高分屏支持
QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)

def _app_dir():
    """可写目录：配置、标注、缓存、日志都放在这里。

    源码运行时是本文件所在目录；冻结成 exe 后是 exe 所在目录——PyInstaller
    单文件模式的 __file__ 指向临时解包目录，重启即消失，不能用来存数据。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _resource_dir():
    """只读资源目录：随程序分发的示例数据等。"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", _app_dir())
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _app_dir()
RES_DIR = _resource_dir()

FONT_EXTS = (".ttf", ".otf", ".ttc", ".otc")


class FontFamilyCombo(QComboBox):
    """字体下拉框（族名列表 + 每种字体自己当样本）。

    **故意不用 QFontComboBox**：进程里一旦用 addApplicationFont 加载过自带字体
    （见 `load_bundled_fonts`），QFontComboBox 在进程退出时会访问已销毁的字体库，
    Windows 上直接 0xC0000005 崩（两种平台都量过；换成普通 QComboBox + 族名列表就不崩）。

    接口跟 QFontComboBox 对齐（currentFont / setCurrentFont / currentFontChanged），
    这样建立下拉框的老代码不用改。
    """

    currentFontChanged = pyqtSignal(QFont)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fill()
        self.currentIndexChanged.connect(self._emit_font_changed)

    def _fill(self):
        self.clear()
        try:
            fams = sorted(QFontDatabase().families())
        except Exception:
            fams = []
        for fam in fams:
            self.addItem(fam)
            # 每一条用它自己那种字画名字：一眼能看出圆不圆、粗不粗
            try:
                self.setItemData(self.count() - 1, QFont(fam), Qt.FontRole)
            except Exception:
                pass

    def refresh(self):
        """字体表变了（比如刚私有加载了自带字体）就重填，保留当前选中项。"""
        cur = self.currentText()
        self.blockSignals(True)
        self._fill()
        self.blockSignals(False)
        self.setFamily(cur)

    def family(self):
        return str(self.currentText() or "")

    def setFamily(self, name):
        """选中某个族名。认不出来也**如实保留**，不许静默停在第一项。

        以前这里直接 findText，找不到就留在 index 0——config 里写着
        "Microsoft YaHei"（字体表里只列了"微软雅黑"这种本地化名）时，下拉框会停到
        列表第一项（这台机器是 Arial），等于悄悄把人的字体换掉。
        """
        name = str(name or "").strip()
        if not name:
            return
        idx = self.findText(name)
        if idx < 0:
            idx = self.findText(name, Qt.MatchFixedString)   # 大小写/全角不管
        if idx < 0:
            self.addItem(name)
            try:
                self.setItemData(self.count() - 1, QFont(name), Qt.FontRole)
            except Exception:
                pass
            idx = self.count() - 1
        self.blockSignals(True)
        self.setCurrentIndex(idx)
        self.blockSignals(False)

    # ---- 跟 QFontComboBox 对齐 ----
    def currentFont(self):
        return QFont(self.family())

    def setCurrentFont(self, font):
        try:
            self.setFamily(font.family())
        except Exception:
            pass

    def _emit_font_changed(self, _idx=0):
        self.currentFontChanged.emit(self.currentFont())


# 阅读页（走 QFont 的那几处）的字体回退链：真有的就用，没有的按这个顺序往下落
BOOK_FONT_FALLBACKS = ("MiSans", "Microsoft YaHei", "微软雅黑", "Segoe UI")
_FONT_MISSING_LOGGED = set()


def installed_families():
    """本机真有的字体族（**含** fonts/ 私有加载的那些）。"""
    try:
        return set(QFontDatabase().families())
    except Exception:
        return set()


def resolve_font_family(name, why=""):
    """把配置里的族名解析成**这台机器上真有**的族名，并记一条替换日志。

    为什么非做这一步不可：`QFont("MiSans")` 在没装的机器上**不报错**——Qt 直接把它
    替成默认衬线字体（本机是宋体）。同一行 17px 字实测：

        请求 MiSans → 墨点 1244 / 墨量 251235
        微软雅黑     → 墨点 2260 / 墨量 475702
        宋体         → 墨点 1499 / 墨量 382245

    所以"看着像宋体"从来不是错觉，就是这条静默替换。富文本那边的 font-family 链本来
    就按"能命中才用"走（量过：'MiSans','微软雅黑' 与 '微软雅黑' 渲染指纹一致），
    不受影响；走 **QFont** 的地方必须过这里：书页正文、卡片、页脚量宽、社区页控件字体。
    """
    name = str(name or "").strip()
    fams = installed_families()
    if not fams:
        return name                      # 字体库都量不到（如 offscreen），别乱改人的配置
    if name in fams:
        return name
    lower = {f.lower(): f for f in fams}
    if name and name.lower() in lower:
        return lower[name.lower()]
    for cand in ([name] if name else []) + [f for f in BOOK_FONT_FALLBACKS if f != name]:
        real = cand if cand in fams else lower.get(cand.lower())
        if real:
            if name and real != name and name not in _FONT_MISSING_LOGGED:
                _FONT_MISSING_LOGGED.add(name)
                log_event("字体「%s」这台机器上没有，实际用「%s」（把字体文件放进 fonts/ 重启就能用上）"
                          % (name, real))
            return real
    return name


def load_bundled_fonts(font_dir=None):
    """把程序目录 `fonts/` 里的字体**私有加载**（QFontDatabase.addApplicationFont）。

    为什么要私有加载，而不是让人装进系统：这类字是**只有这个窗口要用**的
    （社区页排版方案里的 MiSans —— 灵犀那套字看着更圆，靠的就是它）。装进系统等于替人
    改机器、还得管理员权限；私有加载只在进程内生效，把文件删掉就彻底没了。

    字体族名要**另起一张表**：`QFont("MiSans")` 在本机没装时会被 Qt 悄悄替成宋体
    （实测：墨点 1244 vs 雅黑 2260），所以主题里的字体栈必须先命中真装了的族名。

    返回真正加载成功的族名列表（不是文件名）。
    """
    root = font_dir or os.path.join(APP_DIR, "fonts")
    if not os.path.isdir(root):
        return []
    got = []
    try:
        names = sorted(os.listdir(root))
    except Exception:
        return []
    for name in names:
        if not name.lower().endswith(FONT_EXTS):
            continue
        path = os.path.join(root, name)
        try:
            fid = QFontDatabase.addApplicationFont(path)
            if fid < 0:
                continue
            for fam in QFontDatabase.applicationFontFamilies(fid):
                if fam and fam not in got:
                    got.append(fam)
        except Exception:
            continue
    return got

CONFIG_FILE = os.path.join(APP_DIR, "config.json")


def stats_path():
    """阅读统计落在哪。`STEALTHREADER_STATS` 可以指到别处——探针要跑真逻辑，又不能弄脏真账。"""
    override = os.environ.get("STEALTHREADER_STATS")
    if override:
        return override
    return os.path.join(APP_DIR, reading_stats.STATS_NAME)


def sync_state_path():
    """同步的运行时状态（远端 rev / 书 UID 缓存 / 设置时钟 / 墓碑）。

    单独一个文件：config.json 每翻一页就被内存副本整份重写，那些东西放进去会被擦掉。
    `STEALTHREADER_STATS` 指到别处时（探针）跟着一起搬，免得探针跑一遍把真机器的 rev 写坏。
    """
    override = os.environ.get("STEALTHREADER_STATS")
    if override:
        return os.path.join(os.path.dirname(override), "sync_state.json")
    return os.path.join(APP_DIR, "sync_state.json")


SYNC_MIN_GAP_SEC = 15 * 60     # 本地改动触发的防抖；定期接收云端另用 5 分钟节拍
SYNC_PULL_EVERY_SEC = 5 * 60   # 手机回书架后上传；电脑定期接收，没变化只读 manifest


# 行距（字号行高的百分比）、段间距（同样以行高为基准）、页边距（逻辑像素）
LINE_SPACING_MIN = 80
LINE_SPACING_MAX = 250
LINE_SPACING_DEFAULT = 100
PARA_SPACING_MIN = 0
PARA_SPACING_MAX = 200
# 页边距的单位是"字"（1 字 = 一个全角空格宽），随字号字体等比变化：
# 0~3 字 覆盖原来的 0~60px（14pt 新宋体下 1 字 ≈ 19px）
PAGE_MARGIN_MIN = 0.0
PAGE_MARGIN_MAX = 3.0
PAGE_MARGIN_DEFAULT = 1.0
# 首行缩进：1 字符 = 一个全角空格的宽度，所以换字号字体会跟着变
FIRST_LINE_INDENT_MIN = 0.0
FIRST_LINE_INDENT_MAX = 4.0
FIRST_LINE_INDENT_DEFAULT = 2.0
# 翻页时保留的上一页行数。翻一整页仍留几行上文，接续处才不用回头找
PAGE_OVERLAP_LINES = 2
PAGE_OVERLAP_MAX = 5
# 每次滚动的行数：上下箭头与鼠标滚轮共用同一个值（一格 = 这么多行）
ARROW_SCROLL_LINES = 3
ARROW_SCROLL_MAX = 20


def clamp_config_int(config, key, default, low, high):
    """配置里的整数：非法值回落默认，越界值夹到范围内。"""
    try:
        value = int(config.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


def clamp_config_number(config, key, default, low, high):
    """配置里的数值（可为小数）：非法值回落默认，越界值夹到范围内。"""
    try:
        value = float(config.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


# 字号单位：**像素**（Qt 逻辑像素）。书页和社区页（`feed_font_size`）从此同一套单位。
# 2026-11-10 之前书页字号是磅（QFont 的 pointSize，14 = 14pt ≈ 18.7px），老配置在
# `load_config` 里按 ×4/3 换一次（96 DPI 下 pt→px），视觉大小不变。
BOOK_FONT_PX_DEFAULT = 19
BOOK_FONT_PX_MIN = 8
BOOK_FONT_PX_MAX = 60


def migrate_font_unit(file_config, merged):
    """老配置（字号写的是**磅**）一次性换成**像素**：返回 True 表示这次动过。

    只做一次：配置里带上 `font_unit: "px"` 之后再进来就直接返回。
    换算用 96 DPI 的 pt→px（×4/3），所以 13pt → 17px、14pt → 19px，屏幕上大小不变。
    """
    if str((file_config or {}).get("font_unit") or "") == "px":
        return False
    try:
        old_pt = int((merged or {}).get("font_size") or 0)
    except (TypeError, ValueError):
        old_pt = 0
    if old_pt:
        merged["font_size"] = max(BOOK_FONT_PX_MIN,
                                  min(BOOK_FONT_PX_MAX, int(round(old_pt * 4 / 3.0))))
    merged["font_unit"] = "px"
    return True



DEFAULT_CONFIG = {
    "opacity": 0.9,
    "font_size": BOOK_FONT_PX_DEFAULT,      # 像素
    "font_weight": QFont.Normal,
    "font_unit": "px",                       # 迁移标记：老配置（磅）没有这一项
    "font_family": "Microsoft YaHei",
    "line_spacing": LINE_SPACING_DEFAULT,
    "paragraph_spacing": 0,
    "page_margin": 0,          # 老键：像素值（有它就说明是老配置，载入时换算成下面那个）
    "page_margin_chars": PAGE_MARGIN_DEFAULT,   # 页边距：单位"字"，四边相同
    "first_line_indent": FIRST_LINE_INDENT_DEFAULT,
    "paragraph_indent": True,
    "page_overlap_lines": PAGE_OVERLAP_LINES,
    "arrow_scroll_lines": ARROW_SCROLL_LINES,
    # 标题永远不缩进；这个键只作为 txt 猜错标题时的手动开关，不在界面上
    "heading_no_indent": True,
    "peek_key": "ctrl+e",
    "text_color": "rgba(200, 200, 200, 255)",
    "bg_color": "rgba(30, 30, 30, 200)",
    "boss_key": "Esc",
    "solid_key": "ctrl+alt+b",           # 融景「背景用实色」开关（按一下实色、再按一下几乎全透）
    "safe_key": "ctrl+alt+d",            # 安全文档模式（有人看屏幕时应急换文档）
                                         # 不用 ctrl+shift+d：那键在 VSCode/PyCharm 是"运行与调试"、
                                         # 在 Chrome 是"收藏所有标签页"，而全局热键不拦截按键
    "safe_doc_path": "",                 # 留空 = 用内置的安全文档
    # --- 隐形背诵（把 Anki 卡片当成一份文档来背，见 docs/anki-review-design.md）---
    "anki_deck": "",                     # 默认牌组；留空 = 每次进模式时让你挑
    "anki_key": "ctrl+alt+a",            # 进/出隐形背诵
    "anki_swallow_keys": True,           # 背诵时吞掉 空格/回车/1-4/U/R/Esc（想正常打字就 Ctrl+D 收起）
    "anki_conceal": True,                # 进背诵时把 Anki 自己的窗口藏起来（SW_HIDE）
    "anki_api_key": "",                  # AnkiConnect 配了 apiKey 时填这里
    # --- 社区统一流（知乎/V2EX/微博…统一成一种帖子，当第三个内容页，见 docs/community-feed-design.md）---
    "feed_key": "ctrl+alt+f",            # 进/出社区统一流
    "lowkey_key": "e",
    # 锁屏解锁之后静默重启一次（钩子/窗口摆放/显示配置全部重来），起来时保持隐藏
    "restart_on_unlock": True,                   # 社区页有图 ↔ 无图（低调显示），当场生效
                                         # 单个字母只在窗口里有焦点时算（挂全局钩子会跟打字打架）；
                                         # 写成 ctrl+alt+l 这种组合就注册成全局热键
    "feed_lowkey": False,                # 低调显示：社区页不出图、[图] 占位，工位上更不显眼
    # 社区页正文排版方案："lingxi"（灵犀：16px/1.625、段间距 8、标题 24/21/18、代码 13）
    # / "dsh"（14px/1.714、段间距 16、标题 21/19/18、代码 11）/ "classic"（老样子 15px/175%）
    "feed_type_scheme": "lingxi",
    "ghost_mode": False,
    "auto_mode": False,
    # 融景的实色档：背景直接用采到的桌面颜色，不透明（默认还是几乎全透的那一档）
    "auto_bg_solid": False,
    "antishot_mode": False,
    "window_width": 400,
    "window_height": 300,
    "last_local_file": "",
    "last_local_pos": 0,
    # 按书索引的阅读进度：{规范化绝对路径: 读到第几个字}。只留最近 60 本。
    "local_book_positions": {},
    # 书架用的两本账：全书多少字、上次读是什么时候（和位置表同进同出，同样只留 60 本）
    "local_book_totals": {},
    "local_book_times": {},
    # 书架里点过「移出书架」的（books/ 目录里的书删不掉文件，只能先记着不显示）
    "local_book_hidden": [],
    # --- 云端同步（设计见 docs/cloudflare-sync-design.md；这台机器自己的凭据与开关）---
    # 运行时状态（rev / UID 缓存 / 设置时钟）全在 sync_state.json，不放这里：
    # config.json 每翻一页就被整份重写，塞进去会被擦掉。
    "sync": {
        "enabled": False,                     # 总开关；关着就完全不联网
        "base_url": "https://sync.noteklip.org",
        "token": "",
        "books": False,                       # 书文件要不要一起传（默认不传）
        "cookies": True,                      # 登录 Cookie 要不要跨设备（默认要：换机器不用重贴）
        "auto": True,                         # 改了就自动同步（关掉只能手动点）
    }
}

# 内置的安全文档：有人看到屏幕时顶上的那份"工作文档"。
# 体例要像日常工作产出（周报/复盘这类），内容必须完全无敏感信息，
# 一旦配置里指的文件读不出来，就回落这一份——任何时候都不能露出书页。
SAFE_DOC_TEXT = """服务端接口测试周报（第 15 周）

一、本周进展
1. 完成订单中心 v7 接口的用例补全：新增单接口用例 46 条、场景用例 12 条，接口覆盖率 61% 提升到 78%。
2. 测试环境治理：把 host、测试账号、密钥统一收敛到团队环境变量，用例里不再写死地址，换环境只需改一处。
3. 巡检接入执行集：每天 9:30 自动跑一遍核心链路，失败自动拉起群通知，本周拦下 3 次回归问题。
4. 补齐支付回调的幂等校验用例，覆盖重复通知、乱序通知、签名过期三类异常场景。

二、问题与风险
1. 灰度环境偶发超时（约 2% 请求），初步定位为下游依赖抖动，已在用例侧加 3 次重试与超时兜底，仍需下游确认。
2. 部分老接口文档与实现不一致（参数名、错误码），已整理成清单，待各模块负责人确认后统一更新。
3. 测试账号在下班时段会被风控拦截，导致夜间巡检误报，已申请加入白名单。

三、下周计划
1. 补齐退款链路的异常分支用例，重点覆盖部分退款、退款失败重试与对账差异。
2. 把覆盖率采集接进 CI，每次合并自动产出未覆盖接口清单。
3. 与前端对齐联调环境的 Mock 策略，减少相互等待。
4. 整理一份新同学上手说明，含环境变量、常用命令与排查手册。

四、需要协调
1. 退款链路的沙箱账号还缺一个，需要业务侧配合开通。
2. 下周三下午的环境维护窗口，请各模块提前确认无重要联调安排。

五、关键指标
接口覆盖率 61% 提升到 78%；场景用例通过率 96%（上周 92%）；
巡检累计拦下回归问题 3 次；用例平均执行时长 4 分 12 秒（上周 4 分 40 秒）。

六、下周排期
周一：同步灰度超时定位结论，输出待确认清单。
周二至周三：退款链路异常分支用例评审，前端 Mock 策略对齐。
周四：覆盖率接入 CI 联调，产出未覆盖接口清单。
周五：整理上手说明，汇总本周问题与风险，提交周报。

七、结论
整体进度符合预期，无阻塞项；灰度超时问题持续跟进，下周一同步进展。

（本页内容为内部工作记录，请勿外传）"""

DARK_STYLESHEET = """
    QDialog, QWidget { background-color: #2b2b2b; color: #cccccc; }
    QLineEdit { background-color: #3c3c3c; color: white; border: 1px solid #555; padding: 5px; border-radius: 4px; }
    QListWidget { background-color: #333; color: #ddd; border: 1px solid #444; }
    QListWidget::item:selected { background-color: #505050; color: white; }
    QListWidget::item:hover { background-color: #3e3e3e; }
    QPushButton { background-color: #444; color: white; border: 1px solid #555; padding: 5px; border-radius: 4px; }
    QPushButton:hover { background-color: #555; }
    QComboBox { background-color: #3c3c3c; color: white; border: 1px solid #555; padding: 5px; }
    QComboBox QAbstractItemView { background-color: #3c3c3c; color: white; selection-background-color: #505050; }
    QLabel { color: #aaa; }
"""


# 设置页专用样式：左边一列分区、右边一组一张卡片。只按 objectName 命中，
# 不动别处的控件（登录框、目录、牌组列表都是同一套 DARK_STYLESHEET）。
SETTINGS_QSS = """
    QWidget#settingsBody { background: #242424; }
    QListWidget#navList {
        background: #1f1f1f; border: none; border-right: 1px solid #333;
        padding: 10px 8px; outline: none;
    }
    QListWidget#navList::item {
        padding: 9px 12px; margin: 2px 0; border-radius: 6px; color: #b6b6b6;
    }
    QListWidget#navList::item:selected { background: #3a3a3a; color: #ffffff; }
    QListWidget#navList::item:hover { background: #2e2e2e; }
    QWidget#pageBody { background: #242424; }
    QScrollArea, QScrollArea > QWidget > QWidget { background: #242424; }
    QScrollBar:vertical {
        background: #242424; width: 10px; margin: 0; border: none;
    }
    QScrollBar::handle:vertical { background: #4a4a4a; border-radius: 5px; min-height: 30px; }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
    QFrame#card { background: #2d2d2d; border: 1px solid #383838; border-radius: 10px; }
    QLabel#cardTitle { color: #8ab4f8; font-weight: 600; }
    QLabel#rowLabel { color: #d2d2d2; }
    QFrame#footBar { background: #262626; border-top: 1px solid #333; }
    QPushButton#primaryButton {
        background: #3d6df0; border: 1px solid #3d6df0; color: #ffffff; padding: 6px 18px;
    }
    QPushButton#primaryButton:hover { background: #4a7bf8; border-color: #4a7bf8; }
    QPushButton { padding: 6px 14px; border-radius: 6px; }
    QSpinBox, QDoubleSpinBox {
        background: #3c3c3c; color: #ffffff; border: 1px solid #4a4a4a;
        border-radius: 5px; padding: 4px 6px;
    }
    QCheckBox { color: #d6d6d6; spacing: 8px; }
    QCheckBox::indicator {
        width: 15px; height: 15px; border-radius: 4px;
        border: 1px solid #5a5a5a; background: #333333;
    }
    QCheckBox::indicator:hover { border-color: #7a7a7a; }
    QCheckBox::indicator:checked { background: #3d6df0; border-color: #3d6df0; }
    QCheckBox::indicator:disabled { border-color: #3a3a3a; background: #2b2b2b; }
    QPushButton#miniButton {
        background: #383838; border: 1px solid #4a4a4a; color: #d6d6d6; padding: 3px 12px;
    }
    QPushButton#miniButton:hover { background: #434343; border-color: #5c5c5c; }
    QLabel#stateLabel { color: #9a9a9a; }
    QLabel#hintLabel { color: #8a8a8a; }
    QSlider::groove:horizontal { height: 4px; background: #444444; border-radius: 2px; }
    QSlider::handle:horizontal {
        width: 14px; margin: -6px 0; border-radius: 7px; background: #8ab4f8;
    }
"""


# ================= EPUB 解析（仅用标准库） =================
EPUB_SKIP_TAGS = {"script", "style", "head", "title", "meta", "link", "svg"}
EPUB_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
EPUB_BLOCK_TAGS = {
    "p", "div", "br", "hr", "li", "tr", "td", "th", "section", "article",
    "blockquote", "pre", "figure", "figcaption", "h1", "h2", "h3", "h4", "h5", "h6",
}


# 中文排版本不该有的空格：下面这一串是 CJK 汉字/标点/圈号/全角符号，
# 两边都是它们时，中间那个空格是源码换行带出来的（真书里不会这么排）。
_CJK_CLASS = (r"\u2010-\u2027\u2030-\u205e\u2460-\u24ff\u2e80-\u2eff"
              r"\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
              r"\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef")
_CJK_CHAR = re.compile("[%s]" % _CJK_CLASS)
_EPUB_WS = " \t\f\v\u00a0\u3000"


def _clean_epub_line(raw):
    """把一行原文洗成正文里那一行，同时给出 {原始列: 洗完列}。

    注释跳转是按字符偏移找人的，所以"洗掉几个空格"必须算得清——不然 ① 会指到
    隔壁那个字上（实测就是这样：点"有"跳了，点"①"没反应）。
    """
    out, src = [], []
    i, n = 0, len(raw)
    while i < n:
        ch = raw[i]
        if ch in _EPUB_WS:
            j = i
            while j < n and raw[j] in _EPUB_WS:
                j += 1
            out.append(" ")          # 一串空白压成一个空格
            src.append(j - 1)
            i = j
        else:
            out.append(ch)
            src.append(i)
            i += 1
    while out and out[0] == " ":     # strip
        out.pop(0)
        src.pop(0)
    while out and out[-1] == " ":
        out.pop()
        src.pop()
    final, fsrc = [], []
    for k, ch in enumerate(out):
        if (ch == " " and 0 < k < len(out) - 1
                and _CJK_CHAR.match(out[k - 1]) and _CJK_CHAR.match(out[k + 1])):
            continue                 # 中文之间的空格：删
        final.append(ch)
        fsrc.append(src[k])
    return "".join(final), {r: f for f, r in enumerate(fsrc)}


class _EpubHtmlText(HTMLParser):
    """把 XHTML 正文抽成纯文本行，记录每个 id/name 锚点落在哪一行，并标记标题行。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = []
        self._line_maps = []        # 每行"原始列 → 洗完列"，注释跳转要用
        self.ids = {}
        self.links = []             # [(起行, 起列, 止行, 止列, 片段名)]：注释互跳靠它
        self._link_stack = []
        self.heading_lines = {}     # {行号: 标题级别}，级别取自 h1~h6 的编号
        self._buf = []
        self._skip = 0
        self._block_depth = 0       # 现在在不在 <p>/<div> 这种块里面
        self._heading_stack = []    # 正在收集的标题标签（嵌套时取最外层那级）

    def _flush(self):
        raw = "".join(self._buf)
        self._buf = []
        line, mapping = _clean_epub_line(raw)
        if line:
            if self._heading_stack:
                self.heading_lines.setdefault(len(self.lines), self._heading_stack[0])
            self.lines.append(line)
            self._line_maps.append(mapping)

    def _mark(self, attrs):
        for key, value in attrs:
            if key in ("id", "name") and value:
                # 记 (行, 列)：脚注标记夹在句子中间，只记行首会跳到段首去
                self.ids.setdefault(value, (len(self.lines), len("".join(self._buf))))

    def handle_starttag(self, tag, attrs):
        self._mark(attrs)
        if tag == "a":
            href = ""
            for key, value in attrs:
                if key == "href" and value:
                    href = value
                    break
            if "#" in href:
                # 记下这个链接内容的起点：正文里的 ① 就是靠它连到下面注释那一段的
                self._link_stack.append({
                    "frag": href.rsplit("#", 1)[1],
                    "line": len(self.lines),
                    "col": len("".join(self._buf)),
                })
        if tag in EPUB_SKIP_TAGS:
            self._skip += 1
        elif tag in EPUB_BLOCK_TAGS:
            self._flush()
            if tag not in ("br", "hr"):
                self._block_depth += 1
            if tag in EPUB_HEADING_TAGS:
                self._heading_stack.append(int(tag[1]))

    def handle_startendtag(self, tag, attrs):
        self._mark(attrs)
        if tag in EPUB_BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag == "a" and self._link_stack:
            link = self._link_stack.pop()
            if link["frag"]:
                self.links.append((link["line"], link["col"],
                                   len(self.lines), len("".join(self._buf)),
                                   link["frag"]))
        if tag in EPUB_SKIP_TAGS:
            if self._skip:
                self._skip -= 1
        elif tag in EPUB_BLOCK_TAGS:
            self._flush()
            if tag not in ("br", "hr") and self._block_depth:
                self._block_depth -= 1
            if tag in EPUB_HEADING_TAGS and self._heading_stack:
                self._heading_stack.pop()

    def handle_data(self, data):
        if self._skip:
            return
        if self._block_depth:
            # 块里面（<p>/<div>…）源码里的换行只是空白。这本书的脚注标记写成
            # `<sup>\n<a>①</a>\n</sup>`，一换行就把每个 ① 顶成独立一行——
            # 真人："现在每个注释符号都单独成行"。整行 7202 个这样的标记。
            data = data.replace("\n", " ")
            if data:
                self._buf.append(data)
            return
        for i, segment in enumerate(data.split("\n")):
            if i:
                self._flush()
            if segment:
                self._buf.append(segment)

    def finish(self):
        """返回 (纯文本, {锚点: 字符偏移}, {标题行字符偏移: 标题级别}, [(起, 止, 片段)])。"""
        self._flush()
        text = "\n".join(self.lines)
        offsets = [0]
        for line in self.lines:
            offsets.append(offsets[-1] + len(line) + 1)

        def at(line, col):
            """(行, 原始列) → 全文偏移。洗行时删掉的空格要在这里补算回来。"""
            if line >= len(self.lines):
                return len(text)
            mapping = self._line_maps[line]
            if col in mapping:
                return offsets[line] + mapping[col]
            later = [v for k, v in mapping.items() if k >= col]
            if later:
                return offsets[line] + min(later)
            return offsets[line] + len(self.lines[line])

        anchors = {key: at(line, col) for key, (line, col) in self.ids.items()}
        headings = {offsets[idx]: level for idx, level in self.heading_lines.items()}
        links = []
        for start_line, start_col, end_line, end_col, frag in self.links:
            if not frag:
                continue
            start, end = at(start_line, start_col), at(end_line, end_col)
            if end > start:
                links.append((start, end, frag))
        return text, anchors, headings, links


def _epub_local_name(tag):
    return tag.rsplit("}", 1)[-1]


# 注释标记长什么样：圈号、括号号、星号剑号这几类。只用来"补回程"，
# 不影响书自己给了回链的情况。
EPUB_MARKER_RE = re.compile(r"^[①-⑳❶-❿㉑-㉟㊱-㊿⑴-⒇⒈-⒛*＊※†‡]$")


def _epub_links_map(text, docs, file_start):
    """把书里的 `<a href="#片段">` 变成 {字符偏移: 目标字符偏移}，正反都通。

    互跳靠的是书自己的链接：《庄子今注今译》原文的 ①（id Y1_1）指向注释（Z1_1），
    注释的 ①（id Z1_1）指回原文（Y1_1），所以两边的标记都点得动。
    有些书只给了"去"的链接，那就按"两边都是标记符"补一条回来的——不然点进注释就出不来。
    """
    anchor_at = {}
    for target, _body, anchors, _heads, _links in docs:
        base = file_start.get(target, 0)
        for frag, off in anchors.items():
            anchor_at.setdefault(frag, base + off)

    def is_marker(off):
        return 0 <= off < len(text) and bool(EPUB_MARKER_RE.match(text[off]))

    links = {}
    for target, _body, _anchors, _heads, doc_links in docs:
        base = file_start.get(target, 0)
        for start, end, frag in doc_links:
            dst = anchor_at.get(frag)
            if dst is None:
                continue
            src = base + start
            for k in range(src, base + end):
                links[k] = dst
            if dst not in links and is_marker(src) and is_marker(dst):
                links[dst] = src
    return {k: v for k, v in links.items() if k != v}


def _epub_html_to_text(raw_bytes):
    for enc in ("utf-8", "gb18030"):
        try:
            source = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            source = None
    if source is None:
        return "", {}, {}
    # 换行先统一成 \n：这本书的 XHTML 是 CRLF，只认 \n 的话 \r 会留在正文里
    # （行里带着"看不见的换行"，看着还是一个 ① 一行）
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    parser = _EpubHtmlText()
    try:
        parser.feed(source)
        parser.close()
    except Exception:
        pass
    return parser.finish()


EPUB_CHAPTER_TAIL = re.compile(
    r"^(?P<lead>.+?)\s*(?:CHAPTER\s*(?P<num>[IVXLCDM0-9]+)\s*\.?"
    r"|第\s*(?P<cn>[0-9一二三四五六七八九十百零]+)\s*[章节回])\s*$",
    re.IGNORECASE)


def _epub_clean_label(label):
    """有些 epub（如 Gutenberg 版）把插画说明和图注混进目录标题，这里只取末尾的章节号。"""
    label = " ".join((label or "").split())
    match = EPUB_CHAPTER_TAIL.match(label)
    if not match:
        return label
    if match.group("num"):
        return f"CHAPTER {match.group('num').upper()}."
    return f"第 {match.group('cn')} 章"


def _epub_toc_entries(zf, opf_path, manifest):
    """按文档顺序返回 [(zip 内路径, 锚点, 标题, 层级)]：优先 epub3 的 nav，其次 epub2 的 ncx。

    层级就是目录自己的嵌套深度（最外层 = 1），多级目录（卷 / 部 / 章 / 节）都收进来，
    目录页按层级缩进显示。"""
    entries = []
    opf_dir = posixpath.dirname(opf_path)
    nav_href = None
    ncx_href = None
    for item in manifest.values():
        if "nav" in (item.get("properties") or ""):
            nav_href = item["href"]
        if item.get("media-type") == "application/x-dtbncx+xml":
            ncx_href = item["href"]

    def resolve(href):
        base, _, fragment = (href or "").partition("#")
        target = posixpath.normpath(posixpath.join(opf_dir, unquote(base)))
        return target, fragment

    def read_xml(href):
        return ET.fromstring(zf.read(posixpath.normpath(posixpath.join(opf_dir, unquote(href)))))

    try:
        if nav_href:
            root = read_xml(nav_href)
            for nav in root.iter():
                if _epub_local_name(nav.tag) != "nav":
                    continue
                nav_type = (nav.get("{http://www.idpf.org/2007/ops}type")
                            or nav.get("{http://www.w3.org/1999/xhtml}type")
                            or nav.get("type") or "")
                if nav_type != "toc":
                    continue

                def walk(node, depth):
                    """递归走 nav 树：<ol>/<ul> 每嵌套一层，层级 +1；<a> 就是一条目录项。"""
                    for child in node:
                        name = _epub_local_name(child.tag)
                        if name == "a":
                            target, fragment = resolve(child.get("href"))
                            entries.append((target, fragment, "".join(child.itertext()), depth))
                        elif name in ("ol", "ul"):
                            walk(child, depth + 1)
                        else:
                            walk(child, depth)

                for child in nav:
                    walk(child, 0)
        elif ncx_href:
            root = read_xml(ncx_href)

            def walk_points(node, depth):
                """递归走 navMap/navPoint：navPoint 每嵌套一层，层级 +1。"""
                for child in node:
                    if _epub_local_name(child.tag) != "navPoint":
                        walk_points(child, depth)   # 中间可能夹着 navMap 之类的壳
                        continue
                    href, label = None, ""
                    for sub in child:   # navPoint 的直接子节点才是自己的 navLabel / content
                        name = _epub_local_name(sub.tag)
                        if name == "navLabel" and not label:
                            label = "".join(sub.itertext())
                        elif name == "content" and sub.get("src") and href is None:
                            href = sub.get("src")
                    target, fragment = resolve(href)
                    entries.append((target, fragment, label, depth))
                    walk_points(child, depth + 1)   # 子目录项

            walk_points(root, 1)
    except Exception:
        pass
    return [(t, f, l, lv) for t, f, l, lv in entries if l and l.strip()]


def _load_epub(path, file_starts=None):
    """解析 epub，返回 (全文, [(章节标题, 起始字符偏移, 层级), ...], {标题行偏移},
    {注释标记偏移: 对面那一处偏移})。

    传了 file_starts（dict）就顺手填上"每个 spine 文件（zip 内路径）的起始字符偏移"：
    网页那边要拿它把"第几个字"精确换算到"哪一节、节内几分之几"，靠字节比例猜会差 1%。
    """
    with zipfile.ZipFile(path) as zf:
        opf_path = None
        try:
            container = ET.fromstring(zf.read("META-INF/container.xml"))
            for node in container.iter():
                if _epub_local_name(node.tag) == "rootfile" and node.get("full-path"):
                    opf_path = node.get("full-path")
                    break
        except Exception:
            pass
        if not opf_path:
            for name in zf.namelist():
                if name.lower().endswith(".opf"):
                    opf_path = name
                    break
        if not opf_path:
            raise ValueError("找不到 OPF，不是有效的 epub")

        opf_dir = posixpath.dirname(opf_path)
        opf = ET.fromstring(zf.read(opf_path))

        manifest = {}
        spine_ids = []
        for node in opf.iter():
            name = _epub_local_name(node.tag)
            if name == "item":
                manifest[node.get("id")] = {
                    "href": node.get("href") or "",
                    "media-type": (node.get("media-type") or "").lower(),
                    "properties": node.get("properties") or "",
                }
            elif name == "itemref":
                if (node.get("linear") or "yes").lower() != "no":
                    spine_ids.append(node.get("idref"))

        toc = _epub_toc_entries(zf, opf_path, manifest)
        names = set(zf.namelist())

        docs = []  # [(zip 内路径, 该文件纯文本, {锚点: 字符偏移}, {标题行偏移})]
        for idref in spine_ids:
            item = manifest.get(idref)
            if not item or "html" not in item["media-type"]:
                continue
            target = posixpath.normpath(posixpath.join(opf_dir, unquote(item["href"].split("#")[0])))
            if target not in names:
                continue
            body, anchors, headings, links = _epub_html_to_text(zf.read(target))
            if body:
                docs.append((target, body, anchors, headings, links))

        if not docs:
            raise ValueError("epub 里没有可读文字（可能是纯图片书）")

        has_anchors = any(fragment for _target, fragment, _label, _level in toc)

        if toc and has_anchors:
            # 目录指向文件内的锚点：正文原样拼接，不额外插标题行，章节偏移由锚点换算
            doc_anchors = {target: anchors
                           for target, _body, anchors, _heads, _links in docs}
            blocks = []
            file_start = {}
            file_headings = {}
            cursor = 0
            for target, body, _anchors, heads, _links in docs:
                file_start[target] = cursor
                file_headings[target] = heads
                piece = body.strip("\n") + "\n\n"
                blocks.append(piece)
                cursor += len(piece)

            chapters = []
            used_offsets = set()
            bodies = {target: body for target, body, _a, _h, _l in docs}
            for target, fragment, label, level in toc:
                if target not in file_start:
                    continue
                offset = file_start[target] + doc_anchors.get(target, {}).get(fragment, 0)
                if offset in used_offsets:
                    continue
                used_offsets.add(offset)
                chapters.append((_epub_clean_label(label), offset, max(1, int(level or 1))))

            # 目录之外的小标题（h1~h6）也收进目录：级别用标签本身的编号，标题取那一行原文
            for target, offsets in file_headings.items():
                body = bodies.get(target, "")
                for offset, level in offsets.items():
                    absolute = file_start[target] + offset
                    if absolute in used_offsets:
                        continue
                    title = body[offset:].split("\n", 1)[0].strip()
                    if not title or len(title) > 80:
                        continue      # 空行、或者长到不像标题（有些书整段都包在 h3 里）
                    if len(title) > 60:
                        title = title[:60] + "…"
                    used_offsets.add(absolute)
                    chapters.append((title, absolute, max(1, int(level or 1))))
            chapters.sort(key=lambda item: item[1])

            # 标题行 = 原文里的 h1~h6，加上目录标题所在的那一行
            headings = {file_start[target] + offset
                        for target, offsets in file_headings.items()
                        for offset in offsets}
            headings.update(offset for _label, offset, _level in chapters)
            joined = "".join(blocks)
            if file_starts is not None:
                file_starts.update(file_start)
            return (joined, chapters, headings,
                    _epub_links_map(joined, docs, file_start))

        # 目录缺失或只到文件级：一个文件一章，需要时补一行标题
        titles = {}
        for target, _fragment, label, _level in toc:
            titles.setdefault(target, _epub_clean_label(label))

        blocks = []
        chapters = []
        headings = set()
        file_start = {}
        cursor = 0
        for order, (target, body, _anchors, doc_headings, _links) in enumerate(docs):
            first_line = body.split("\n", 1)[0].strip()
            title = titles.get(target, "")
            if not title:
                title = first_line if 0 < len(first_line) <= 60 else f"第 {order + 1} 节"

            prepended = first_line != title
            chunk = f"{title}\n\n{body}" if prepended else body
            piece = chunk.strip("\n") + "\n\n"

            chapters.append((title, cursor, 1))
            headings.add(cursor)  # 标题行本身
            shift = len(title) + 2 if prepended else 0
            file_start[target] = cursor + shift   # 这一段正文（不含补的标题行）的起点
            used = {cursor}
            for offset, level in doc_headings.items():
                absolute = cursor + shift + offset
                if absolute in used:
                    continue      # 这一段的首行本身就是个标题：别和上面那条重名重位
                title = body[offset:].split("\n", 1)[0].strip()
                if not title or len(title) > 80:
                    continue
                used.add(absolute)
                chapters.append((title[:60], absolute, max(1, int(level or 1))))
                headings.add(absolute)
            blocks.append(piece)
            cursor += len(piece)

        chapters.sort(key=lambda item: item[1])
        joined = "".join(blocks)
        if file_starts is not None:
            file_starts.update(file_start)
        return joined, chapters, headings, _epub_links_map(joined, docs, file_start)


def load_epub_with_headings(path):
    """解析 epub，额外返回标题行偏移（首行缩进要用它来跳过标题）。"""
    return _load_epub(path)


def load_epub_text(path, file_starts=None):
    """解析 epub，返回 (全文, [(章节标题, 起始字符偏移, 层级), ...])。

    file_starts 传 dict 时顺带填上每个 spine 文件的起始字符偏移（见 _load_epub）。
    """
    text, chapters, _headings, _links = _load_epub(path, file_starts)
    return text, chapters


# 偏移表的 schema：2 起多一张 files（每个 spine 文件的起始字符偏移）。
# 网页那边见到 schema>=2 才敢按文件锚点换算，不然退回老的"按字节比例"。
INDEX_SCHEMA = 2


def book_char_index(path):
    """给多端阅读页用的章节偏移表：总字数 + 每章起始字符偏移 + 层级（+ 每个文件的起点）。

    坐标就是本机那套：pos 是"抽出来的纯文本里第几个字"，所以网页/手机上读到的位置
    和桌面端是同一个数，不需要换算。纯派生数据，算不出来返回 None 就好。

    schema 2 多了 files：[{path: zip 内路径, start: 该文件正文的起始字符偏移}, ...]（按 start 升序）。
    网页端的书是按文件切节的，有了这张表，把"第几个字"换成"哪一节 + 节内比例"是精确的；
    只按字节比例猜的话，同一本书能差 1%（十几页）。
    """
    files = {}
    try:
        if str(path or "").lower().endswith(".epub"):
            text, chapters = load_epub_text(path, files)
        else:
            text = read_book_text_quietly(path)
            chapters = []
    except Exception:
        return None
    total = len(text or "")
    if total <= 0:
        return None
    sections = []
    for row in chapters or []:
        try:
            title = str(row[0] or "").strip()[:120]
            start = max(0, int(row[1]))
            level = int(row[2]) if len(row) > 2 else 1
        except Exception:
            continue
        sections.append({"title": title, "start": start, "level": max(1, min(9, level))})
    sections.sort(key=lambda s: s["start"])
    payload = {"schema": INDEX_SCHEMA, "total": total, "sections": sections}
    if files:
        # 一节一个文件的书占绝大多数：有了这张表，网页端不用再按字节比例瞎猜位置
        rows = []
        for target, start in sorted(files.items(), key=lambda kv: kv[1]):
            try:
                rows.append({"path": str(target), "start": max(0, int(start))})
            except Exception:
                continue
        if len(rows) > 1:
            payload["files"] = rows
    return payload


def read_book_text_quietly(path):
    """只读地把一本书读成纯文本（书架算"一共多少字"用）。

    读不了就返回空串：书架是列表不是阅读器，某本坏了不该弹窗、也不该记一条错误日志。
    """
    if not path:
        return ""
    try:
        if not os.path.exists(path):
            return ""
    except Exception:
        return ""
    if path.lower().endswith(".epub"):
        try:
            text, _chapters = load_epub_text(path)
            return text or ""
        except Exception:
            return ""
    for enc in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
        except Exception:
            return ""
    return ""


BOOK_EXTS = (".txt", ".epub", ".md")
SHELF_KEEP = 60          # 书架只留最近这么多本（和位置表一致）


def list_book_files(folder):
    """books/ 目录第一层里的书（不递归：里面再深的目录不算书架）。"""
    if not folder or not os.path.isdir(folder):
        return []
    out = []
    try:
        for name in os.listdir(folder):
            if os.path.splitext(name)[1].lower() in BOOK_EXTS:
                full = os.path.join(folder, name)
                if os.path.isfile(full):
                    out.append(full)
    except Exception:
        return []
    return out


def when_text(ts):
    """时间戳 → "3 小时前" / "5 天前" / "2026-03-02"（书架那一列）。"""
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    delta = max(0.0, time.time() - ts)
    if delta < 300:
        return "刚刚"
    if delta < 3600:
        return "%d 分钟前" % int(delta // 60)
    if delta < 86400:
        return "%d 小时前" % int(delta // 3600)
    if delta < 86400 * 30:
        return "%d 天前" % int(delta // 86400)
    return time.strftime("%Y-%m-%d", time.localtime(ts))


# ================= txt 的标题识别（没有结构信息，只能按字面规则猜） =================
TXT_HEADING_PATTERN = re.compile(
    r"^(?:"
    r"第\s*[0-9０-９一二三四五六七八九十百千零两]+\s*[章节節回卷篇部集]"
    r"|(?:CHAPTER|PART|BOOK)\s+[IVXLCDM0-9]+\.?"
    r"|(?:序|序言|自序|序章|前言|引子|楔子|导读|后记|後記|尾声|尾聲|附录|附錄|目录|目錄"
    r"|版权|版權|献词|獻詞|致谢|致謝|译后记|譯後記|作者简介|作者簡介)(?:\s|$|[:：])"
    r")",
    re.IGNORECASE)
TXT_HEADING_MAX_LEN = 40
TXT_HEADING_TAIL = "。！？；：，、…—.!?;:,"


def normalize_chapter_levels(chapters):
    """让层级从 1 开始。有的书目录整棵都从第 2 层起（顶层是 h2），不归一化会整体歪一格。"""
    if not chapters:
        return chapters
    base = min(int(c[2]) for c in chapters)
    if base <= 1:
        return chapters
    return [(c[0], c[1], int(c[2]) - base + 1) for c in chapters]


def _txt_heading_level(line):
    """txt 没有层级信息，只能按关键词粗分：卷/部/篇 是上层，章/节/回 是下层。"""
    if re.match(r"^第\s*[0-9０-９一二三四五六七八九十百千零两]+\s*[卷部篇集]", line):
        return 1
    if re.match(r"^第\s*[0-9０-９一二三四五六七八九十百千零两]+\s*[章节節回]", line):
        return 2
    return 1


def txt_chapters_from_headings(text, offsets):
    """把猜出来的标题行整理成目录：[(标题, 偏移, 层级)]（层级归一化后从 1 起）。"""
    chapters = []
    for offset in sorted(offsets or []):
        line = text[offset:].split("\n", 1)[0].strip()
        if line:
            chapters.append((line[:60], int(offset), _txt_heading_level(line)))
    return normalize_chapter_levels(chapters)


def detect_txt_headings(text):
    """猜哪些行是标题：以"第X章/序/前言"这类词打头，行要短，且不以句末标点收尾。
    返回行的起始偏移集合（行首带空格时按行首算，和文本块的位置对齐）。"""
    offsets = set()
    position = 0
    for line in text.split("\n"):
        stripped = line.strip()
        if (stripped and len(stripped) <= TXT_HEADING_MAX_LEN
                and not stripped.endswith(tuple(TXT_HEADING_TAIL))
                and TXT_HEADING_PATTERN.match(stripped)):
            offsets.add(position)
        position += len(line) + 1
    return offsets


# ================= Windows 防截屏 API 封装 =================
def set_window_protection(hwnd, enable=True):
    try:
        user32 = ctypes.windll.user32
        WDA_NONE = 0x00000000
        WDA_MONITOR = 0x00000001
        WDA_EXCLUDEFROMCAPTURE = 0x00000011  # Win10 2004+

        mode = WDA_EXCLUDEFROMCAPTURE if enable else WDA_NONE
        user32.SetWindowDisplayAffinity(hwnd, mode)
    except Exception as e:
        print(f"防截屏设置失败: {e}")


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint),
                ("rcMonitor", ctypes.c_long * 4),
                ("rcWork", ctypes.c_long * 4),
                ("dwFlags", ctypes.c_uint)]


def window_on_real_screen(hwnd):
    """窗口是否落在某块"真实存在"的屏幕上。用 Win32 的 MonitorFromWindow 问系统，
    不经过 Qt——Qt 会缓存过期屏幕布局，拔过显示器后会把窗口安排到不存在的屏幕坐标里。

    必须声明原型：不声明时 ctypes 把 HWND 按 32 位 int 传、把 HMONITOR 按 32 位 int 收，
    64 位下句柄低 32 位碰巧为 0 就会被判成"不在任何屏幕上"，于是窗口被平白挪走。"""
    try:
        user32 = ctypes.windll.user32
        return bool(user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 0))  # MONITOR_DEFAULTTONULL
    except Exception:
        return True  # 校验失败时别乱动窗口


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def window_rect(hwnd):
    """窗口的物理像素矩形 (left, top, right, bottom)，失败返回 None。"""
    try:
        user32 = ctypes.windll.user32
        r = _RECT()
        if not user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r)):
            return None
        return (r.left, r.top, r.right, r.bottom)
    except Exception:
        return None



_tb_user32 = None


def _tb_api():
    global _tb_user32
    if _tb_user32 is None:
        lib = ctypes.windll.user32
        lib.WindowFromPoint.argtypes = [_POINT]
        lib.WindowFromPoint.restype = ctypes.c_void_p
        lib.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        lib.GetClassNameW.restype = ctypes.c_int
        lib.GetParent.argtypes = [ctypes.c_void_p]
        lib.GetParent.restype = ctypes.c_void_p
        lib.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        lib.GetAncestor.restype = ctypes.c_void_p
        _tb_user32 = lib
    return _tb_user32


def point_on_taskbar(x, y):
    """屏幕坐标 (x, y) 是不是压在任务栏上（副屏的任务栏、自动隐藏的都算）。

    偷瞄时点一下任务栏，意思就是"我要去用别的程序了"：这一下要当场把书页收走，
    比盯着"前台进程变了"快一截。判定靠窗口类名往上找 Shell_TrayWnd /
    Shell_SecondaryTrayWnd——点开始菜单、时钟、托盘图标都落在它们里面。
    """
    try:
        u = _tb_api()
        hwnd = u.WindowFromPoint(_POINT(int(x), int(y)))
        for _ in range(8):
            if not hwnd:
                return False
            buf = ctypes.create_unicode_buffer(64)
            if u.GetClassNameW(ctypes.c_void_p(hwnd), buf, 64):
                if buf.value in TASKBAR_CLASSES:
                    return True
            hwnd = u.GetParent(ctypes.c_void_p(hwnd))
        return False
    except Exception:
        return False


def force_window_to_primary(hwnd, margin=60):
    """Win32 物理挪回主屏工作区左上角（绕过 Qt 可能过期的坐标映射，挪完 Qt 会自己同步回来）。"""
    try:
        user32 = ctypes.windll.user32
        hmon = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 1)  # MONITOR_DEFAULTTOPRIMARY
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(mi)
        if not hmon or not user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(mi)):
            return False
        x, y = mi.rcWork[0] + margin, mi.rcWork[1] + margin
        SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
        user32.SetWindowPos(ctypes.c_void_p(hwnd), None, x, y, 0, 0,
                            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        return True
    except Exception:
        return False


# ================= 重新启动要用到的三小块 =================
SINGLE_INSTANCE_MUTEX = "StealthReader_SingleInstance"
# 启动器再点一次时，第二个进程撞上互斥体：它不该只弹一句"已经在运行了"，
# 而是把已经在跑的那个**亮出来**（2026-10-27：人在隐藏状态下点快捷方式，屏幕上什么都没发生）。
SINGLE_INSTANCE_WAKE = "StealthReader_Wake"


def parse_restart_wait(argv):
    """命令行里 `--restart-wait <pid>` 的那个 pid（没有就 None）。

    重新启动时由老进程把**自己的 pid** 塞进来：新进程先等它真的退出，再去抢单实例互斥体，
    否则就会撞上"StealthReader 已经在运行了"的弹窗（老进程退出前还要拆钩子、等 Anki 收盘）。
    """
    try:
        args = list(argv or [])
        for i, arg in enumerate(args[:-1]):
            if arg == "--restart-wait":
                return int(args[i + 1])
    except Exception:
        pass
    return None


def parse_hidden_flag(argv):
    """命令行里有没有 `--hidden`：解锁后台重启时起来就藏着，别把窗口弹到人脸上。"""
    return "--hidden" in list(argv or [])


def _pid_alive(pid):
    """这个 pid 还在跑吗（Win32 问，不依赖第三方库）。"""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        h = kernel32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong(0)
        ok = kernel32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
        kernel32.CloseHandle(ctypes.c_void_p(h))
        return bool(ok) and code.value == 259               # STILL_ACTIVE
    except Exception:
        return False


def acquire_single_instance(create=None, attempts=30, delay=0.2, sleep=None):
    """抢"只能有一个"的互斥体，抢不到就等一会儿再来（最多 attempts×delay 秒）。

    为什么要等：重启是"新进程先起来、老进程随后退出"，老进程拆钩子、等 Anki 收盘可能要几秒，
    强杀之后更是这样。以前只试一次，撞上就弹"已经在运行了"——那个提示框自己还是阻塞的，
    pythonw 下连日志都不写，看上去就是"应用没起来"（2026-10-22 真撞上一次）。
    """
    create = create or (lambda: (ctypes.windll.kernel32.CreateMutexW(
        None, False, SINGLE_INSTANCE_MUTEX), ctypes.windll.kernel32.GetLastError()))
    sleep = sleep or time.sleep
    handle = None
    for i in range(max(1, int(attempts))):
        handle, err = create()
        if err != 183:                      # 0 = 抢到了；别的错误码也照常往下走
            return handle, True
        try:
            ctypes.windll.kernel32.CloseHandle(handle)   # 183：先放掉自己这个句柄
        except Exception:
            pass
        handle = None
        if i + 1 < attempts:
            sleep(delay)
    return None, False


def create_wake_event():
    """在跑的那个进程建一个自动复位的命名事件，专门给"叫醒"用。"""
    try:
        return ctypes.windll.kernel32.CreateEventW(
            None, False, False, SINGLE_INSTANCE_WAKE)
    except Exception:
        return None


def signal_wake(name=None):
    """叫醒已经在跑的那个：返回 True 表示它收到了（老版本没有这个事件，会返回 False）。"""
    name = name or SINGLE_INSTANCE_WAKE
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenEventW(0x0002, False, name)         # EVENT_MODIFY_STATE
        if not h:
            return False
        try:
            return bool(k32.SetEvent(h))
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def release_single_instance_mutex():
    """放下单实例互斥体（重新启动前用：先放手，新进程才敢起来）。

    互斥体只在 `__main__` 里创建过；被探针 import 时没有这个全局量，直接说"没有"。
    """
    global _mutex
    try:
        h = globals().get("_mutex")
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(h))
        _mutex = None
        return True
    except Exception:
        return False


# ================= 轻量事件日志（排查老板键之类"偶尔失灵"的问题）=================
def log_event(msg):
    """追加一行到 main.py 旁边的 stealthreader.log，失败静默（日志不能反过来影响功能）。"""
    try:
        path = os.path.join(APP_DIR, "stealthreader.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


# ================= 划线高亮 / 书签数据（按书存放，与设置分开）=================
# 位置一律用"全文字符偏移"。本地正文就是 local_full_text 的一段纯切片，所以偏移在翻页、
# 改字号、改窗口大小、重启之后都仍然精确，不会漂。
ANNOTATION_COLORS = {
    "yellow": (255, 214, 102),
    "green": (140, 224, 140),
    "blue": (130, 190, 255),
    "pink": (255, 160, 200),
    "purple": (200, 160, 255),
}
ANNOTATION_COLOR_NAMES = [("yellow", "黄色"), ("green", "绿色"), ("blue", "蓝色"),
                          ("pink", "粉色"), ("purple", "紫色")]


# ================= Anki 卡片 → 我们自己的"文档"（隐形背诵） =================

def filter_anki_css(css):
    """卡片模板的 CSS 里只保留"像文档"的部分。

    保留：颜色、居中、表格、边距（Qt 支持 CSS 2.1 的一个子集）。
    丢掉：字号/字体（必须由阅读设置说了算，否则调了字号卡片不动，一眼看出不是同一份文档）、
    定位/flex/grid/宽高/动画（QTextEdit 不是浏览器，照着渲染只会走样，而**走样比空白更可疑**）。
    """
    if not css:
        return ""
    css = re.sub(r"(?is)/\*.*?\*/", "", css)
    drop = {"font-size", "font-family", "line-height", "position", "display", "float",
            "flex", "flex-direction", "justify-content", "align-items", "grid",
            "width", "height", "max-width", "min-width", "max-height", "min-height",
            "transform", "animation", "transition", "z-index", "overflow", "white-space",
            "content", "box-shadow", "filter"}

    def keep(m):
        selector, body = m.group(1).strip(), m.group(2)
        props = []
        for decl in body.split(";"):
            if ":" not in decl:
                continue
            prop = decl.split(":", 1)[0].strip().lower()
            if prop in drop or prop.startswith("-"):
                continue
            props.append(decl.strip())
        if not props or selector.startswith("@"):
            return ""
        return f"{selector} {{ {'; '.join(props)}; }}"

    return re.sub(r"(?is)([^{}]+)\{([^{}]*)\}", keep, css).strip()


def _strip_anki_furniture(html):
    """剥掉卡片模板的 CSS/JS，并清掉内联字号。

    实测：Anki 渲染的卡片 HTML 开头就是一大段 <style>（2000 多字符里大半是 CSS），必须整块拿掉；
    卡片里还带内联 style="font-size:20px"，不清掉的话"字号设置"对卡片时灵时不灵。
    """
    html = re.sub(r"(?is)<style[^>]*>.*?</style>", "", html)
    html = re.sub(r"(?is)<script[^>]*>.*?</script>", "", html)
    html = re.sub(r"(?is)<link[^>]*>", "", html)

    def fix_style(m):
        style = re.sub(r"(?i)(font-size|font-family|line-height|white-space)\s*:[^;\"']*;?", "",
                       m.group(1))
        style = style.strip().strip(";").strip()
        return f'style="{style}"' if style else ""

    html = re.sub(r'(?i)style="([^"]*)"', fix_style, html)
    html = re.sub(r"(?i)</?font[^>]*>", "", html)
    return html


def simplify_anki_html(html):
    """卡片 HTML → 能塞进 QTextEdit、并且像一份文档的 HTML。返回 (html, 音频文件名列表)。

    1. 剥掉 <style>/<script> 与内联字号（见 _strip_anki_furniture）；
    2. `[sound:xxx.mp3]` 从显示文本里删掉，文件名交给调用方——播放走 Anki 自己的
       `guiPlayAudio`（它懂 [sound:]、{{tts:}} 与自动播放策略，比我们自建播放器准得多）；
    3. `class="cloze"` 的挖空加粗显示（文本模式下挖空本来就是这个样子）。
    图片的 <img> 保留，由 QTextDocument 的 baseUrl 去 collection.media 里取。
    """
    if not html:
        return "", []
    sounds = re.findall(r"\[sound:([^\]]+)\]", html)
    html = re.sub(r"\[sound:[^\]]+\]", "", html)
    html = re.sub(r'(?is)<span[^>]*class="[^"]*\bcloze\b[^"]*"[^>]*>(.*?)</span>', r"<b>\1</b>", html)
    return _strip_anki_furniture(html).strip(), sounds


def annotations_file():
    return os.path.join(APP_DIR, "annotations.json")


def load_annotations():
    try:
        with open(annotations_file(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_annotations(data):
    """整份重写：先写临时文件再替换，避免写一半断电留下坏档。"""
    try:
        path = annotations_file()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception as e:
        log_event(f"保存划线/书签失败: {e}")
        return False


def highlight_color(name, alpha=95):
    r, g, b = ANNOTATION_COLORS.get(name, ANNOTATION_COLORS["yellow"])
    return QColor(r, g, b, alpha)


def make_dot_icon(name, checked=False, size=20):
    """色点：选中的当前色外加一圈白环。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    c = size / 2.0
    if checked:
        p.setPen(QPen(QColor(255, 255, 255, 235), 2))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(c, c), c - 1.5, c - 1.5)
    p.setPen(Qt.NoPen)
    p.setBrush(highlight_color(name, 255))
    p.drawEllipse(QPointF(c, c), c - 4.0, c - 4.0)
    p.end()
    return QIcon(pm)


def make_pen_icon(color_name, active, size=20):
    """划线 / 取消划线共用同一支笔，只靠状态区分：
    没划线时笔是灰的、下面那一道是虚线；已划线时笔提亮、那一道变成该划线的实色。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    body = QColor(232, 234, 237) if active else QColor(174, 180, 189)
    # 笔杆（斜的圆头粗线）+ 笔尖
    p.setPen(QPen(body, 4.0, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QPointF(7.0, 12.0), QPointF(12.6, 5.6))
    p.setPen(QPen(body, 2.2, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QPointF(5.6, 13.6), QPointF(7.4, 11.8))
    # 笔底下那一道就是"划线"本身
    if active:
        r, g, b = ANNOTATION_COLORS.get(color_name, ANNOTATION_COLORS["yellow"])
        p.setPen(QPen(QColor(r, g, b, 255), 3.2, Qt.SolidLine, Qt.RoundCap))
    else:
        p.setPen(QPen(QColor(174, 180, 189, 200), 2.0, Qt.DashLine, Qt.RoundCap))
    p.drawLine(QPointF(3.6, 17.2), QPointF(16.4, 17.2))
    p.end()
    return QIcon(pm)


# 现代感的深色弹出菜单（原生 QMenu 那套灰白边框太出戏）
MODERN_MENU_QSS = """
QMenu {
    background-color: rgba(30, 33, 38, 246);
    border: 1px solid rgba(255, 255, 255, 30);
    border-radius: 10px;
    padding: 6px;
}
QMenu::item {
    padding: 7px 18px 7px 14px;
    border-radius: 7px;
    color: #e8eaed;
    font-size: 13px;
}
QMenu::item:selected { background-color: rgba(255, 255, 255, 34); color: #ffffff; }
QMenu::item:disabled { color: rgba(232, 234, 237, 90); }
QMenu::separator { height: 1px; background: rgba(255, 255, 255, 28); margin: 5px 10px; }
"""

PANEL_QSS = """
#card {
    background-color: rgba(32, 35, 40, 242);
    border: 1px solid rgba(255, 255, 255, 26);
    border-radius: 8px;
}
#card QPushButton {
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: #e6e9ed;
    font-size: 13px;
    padding: 5px 9px;
}
#card QPushButton:hover { background-color: rgba(255, 255, 255, 32); }
#card QPushButton:pressed { background-color: rgba(255, 255, 255, 50); }
#card QFrame[sep="1"] { background-color: rgba(255, 255, 255, 26); max-width: 1px; border: none; }
"""


def modernize_menu(menu):
    """给 QMenu 套上圆角深色皮（原生外观太"系统设置"了）。

    **必须带 `WindowStaysOnTopHint`**：主窗口本身是常驻顶层（`Qt.Tool |
    WindowStaysOnTopHint`，见 initUI），菜单不顶层就会被正文页盖住——
    菜单确实弹了、也抓了键盘，但人在屏幕上找不到它（cq / ce 都遇到过）。
    """
    try:
        menu.setAttribute(Qt.WA_TranslucentBackground)
        menu.setWindowFlags(menu.windowFlags() | Qt.FramelessWindowHint
                            | Qt.NoDropShadowWindowHint | Qt.WindowStaysOnTopHint)
        menu.setStyleSheet(MODERN_MENU_QSS)
    except Exception:
        pass
    return menu


def keep_above_page(widget):
    """把窗口提到正文页上面——对话框和菜单共用同一条规矩。

    正文页是常驻顶层（`Qt.Tool | WindowStaysOnTopHint`，见 initUI）。Win32 里
    "顶层带"整个高于普通层，所以子对话框不带顶层标志就只在普通层：正文页一铺
    过来，对话框就被压在下面（使用者报的正是"阅读统计页被正文页盖住"——
    量过：正文页 WS_EX_TOPMOST=True，统计页 False，Z 序排在正文页后面）。
    """
    try:
        widget.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    except Exception:
        pass
    return widget


class HighlightActionPanel(QWidget):
    """划选或点中划线后浮出的小面板（非模态）。

    它本身就是"确认"这一步：点了色点才算划线。滚轮、点别处、按键盘、Esc 关掉都算
    不确认（hideEvent 里报 cancelled），这样手上多带一下不会被误当成划线。
    """

    chosen = pyqtSignal(str)        # "default" / "color:xxx" / "note" / "copy" / "delete"
    cancelled = pyqtSignal()
    wheel_scrolled = pyqtSignal(int)

    def __init__(self, parent=None, mode="new", current_color="yellow", has_note=False):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint
                         | Qt.NoDropShadowWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.mode = mode
        self._acted = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)   # 扁平：不留投影空间
        card = QFrame()
        card.setObjectName("card")

        row = QHBoxLayout(card)
        row.setContentsMargins(6, 4, 6, 4)
        row.setSpacing(2)

        def add_text_btn(label, key, tip, icon=None):
            b = QPushButton(label)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            if icon is not None:
                b.setIcon(icon)
                b.setIconSize(QSize(16, 16))
            b.clicked.connect(lambda _=False, k=key: self._fire(k))
            row.addWidget(b)
            return b

        # 划线 / 取消划线：同一个位置、同一支笔，只靠图标状态区分，不做成最右边另一个按钮
        marked = mode == "existing"
        add_text_btn("取消划线" if marked else "划线",
                     "delete" if marked else "default",
                     "取消这条划线（带笔记会再问一次）" if marked else "用上次的颜色划线",
                     icon=make_pen_icon(current_color, marked))
        for name, label in ANNOTATION_COLOR_NAMES:
            b = QPushButton()
            b.setFixedSize(26, 26)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(f"划成{label}" if mode == "new" else f"改成{label}")
            b.setIcon(make_dot_icon(name, name == current_color))
            b.setIconSize(QSize(18, 18))
            b.clicked.connect(lambda _=False, n=name: self._fire("color:" + n))
            row.addWidget(b)
        row.addWidget(self._separator())
        add_text_btn("编辑想法" if has_note else "想法", "note",
                     "编辑这条划线的笔记" if has_note else "划线并写点想法")
        add_text_btn("复制", "copy", "复制原文")
        outer.addWidget(card)
        self.setStyleSheet(PANEL_QSS)

    def _separator(self):
        sep = QFrame()
        sep.setProperty("sep", "1")
        sep.setFixedWidth(1)
        return sep

    def _fire(self, key):
        self._acted = True
        self.chosen.emit(key)

    def hideEvent(self, event):
        if not self._acted:
            self.cancelled.emit()
        super().hideEvent(event)

    def wheelEvent(self, event):
        # 滚轮 = 不确认，但滚轮本身照常翻页（交给窗口去补这一下）
        self.wheel_scrolled.emit(event.angleDelta().y())
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()          # Esc 关掉 = 不确认
        event.accept()


# ================= 低级输入钩子（偷瞄模式：全局滚轮翻页） =================
# 钩子回调由 Windows 在毫秒级内强拆超时者，所以这里只做判断和转发，
# 真正的翻页通过 Qt 队列信号回到主线程慢慢做。任何退出路径都必须调用 uninstall，
# 否则泄漏的钩子会让全系统滚轮发卡。
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_MOUSEWHEEL = 0x020A
# 鼠标按下类消息。0x0203 是"左键双击"不是中键（中键是 0x0207），这里以前标错了，
# 结果左键双击会被当成中键按下而退出偷瞄。
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONDBLCLK = 0x0206
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONDBLCLK = 0x0209

# 会话通知（锁屏 / 解锁）：解锁后 WH_KEYBOARD_LL 往往已经被系统悄悄摘掉，
# 见 check_hotkeys_alive() 的说明——所以把"解锁"当成重挂热键的明确触发点。
WM_DISPLAYCHANGE = 0x007E
WM_DPICHANGED = 0x02E0
WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOGON = 0x5
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
NOTIFY_FOR_THIS_SESSION = 0


class _MSG(ctypes.Structure):
    """Windows MSG（只用到 message / wParam 两个字段，其余照原样排布以对齐）。"""
    _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                ("wParam", ctypes.c_void_p), ("lParam", ctypes.c_void_p),
                ("time", ctypes.c_uint32), ("pt_x", ctypes.c_long), ("pt_y", ctypes.c_long)]
WM_XBUTTONDOWN = 0x020B
# 非客户区（标题栏 / 边框 / 滚动条）另有一套消息，之前一个都没接，
# 所以点别人家窗口的标题栏也退不出偷瞄。
WM_NCLBUTTONDOWN = 0x00A1
WM_NCRBUTTONDOWN = 0x00A4
WM_NCMBUTTONDOWN = 0x00A8
# 只有右键 / 中键 / 侧键退出偷瞄。左键（含双击、含标题栏上的左键）一律放行且不退出：
# 偷瞄的时候还要能照常点工作窗口，点一下就被踢出去没法干活。
MOUSE_EXIT_MESSAGES = {WM_RBUTTONDOWN, WM_RBUTTONDBLCLK, WM_MBUTTONDOWN,
                       WM_MBUTTONDBLCLK, WM_XBUTTONDOWN,
                       WM_NCRBUTTONDOWN, WM_NCMBUTTONDOWN}
# 偷瞄时在**自己窗口里**按右键：出右键菜单，不退出偷瞄（落在别的程序上还是老规矩：
# 退出偷瞄，并把这一下放行给下面那个应用）。
PEEK_MENU_MESSAGES = {WM_RBUTTONDOWN, WM_RBUTTONDBLCLK}
# 左键平时一律放行（偷瞄着还要能点工作窗口）。唯一例外：点在任务栏上——
# 那是在换程序，书页得当场上收（真人 2026-11-05：「检测到鼠标在任务栏区域点击时就退出 ce」）。
TASKBAR_CLICK_MESSAGES = {WM_LBUTTONDOWN, WM_LBUTTONDBLCLK, WM_NCLBUTTONDOWN}
TASKBAR_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")

VK_MODIFIER_TOKENS = {"ctrl", "control", "alt", "shift", "win", "windows", "cmd", "menu"}
VK_CODES = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12, "shift": 0x10,
    "win": 0x5B, "windows": 0x5B, "cmd": 0x5B,
    "esc": 0x1B, "escape": 0x1B, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "scrolllock": 0x91, "pause": 0x13, "printscreen": 0x2C,
}
VK_CODES.update({f"f{i}": 0x6F + i for i in range(1, 13)})


def parse_hotkey_vk(text):
    """'ctrl+e' -> (主键 VK, {修饰键 VK})。认不出就返回 (None, set())，
    此时按键一律当"退出输入"放行，不吞键——宁可功能弱一点，不能吞掉用户的键。"""
    tokens = [t.strip().lower() for t in (text or "").split("+") if t.strip()]
    if not tokens:
        return None, set()
    mods, main = set(), None
    for token in tokens:
        vk = VK_CODES.get(token)
        if vk is None and len(token) == 1:
            vk = ord(token.upper())
        if vk is None:
            return None, set()
        if token in VK_MODIFIER_TOKENS:
            mods.add(vk)
        elif main is None:
            main = vk
        else:
            return None, set()
    if main is None:
        return None, set()
    return main, mods


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", _POINT), ("mouseData", ctypes.c_ulong), ("flags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", ctypes.c_ulong), ("scanCode", ctypes.c_ulong),
                ("flags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t)]


# 隐形背诵要吞掉的键（**只有这 9 个**，其余一律放行，免得妨碍人家干活）。
# 小键盘 1-4 也认（NumLock 开着时才是这几个 vk；关着时发的是 VK_END 之类，认不出来就不吞）。
REVIEW_KEY_NAMES = {
    0x20: "space", 0x0D: "enter", 0x1B: "esc", 0x55: "u", 0x52: "r",
    0x31: "1", 0x32: "2", 0x33: "3", 0x34: "4",
    0x61: "1", 0x62: "2", 0x63: "3", 0x64: "4",
}
# 设置里关掉"偷瞄时也捕获空格/回车"之后，全局层仍然要收这些（评分与退出必须能收到）
REVIEW_KEY_NAMES_MIN = {"1", "2", "3", "4", "u", "r", "esc"}

# 偷瞄 + 社区页时归我们的键（vkCode → Qt 键码）。**不含 Esc**：Esc 仍然是"退出偷瞄"。
# 字母的 vkCode 正好等于 ASCII 大写，Qt 的 Qt.Key_A…Qt.Key_Z 也是这个值。
FEED_KEY_NAMES = {
    0x20: Qt.Key_Space, 0x0D: Qt.Key_Return, 0x08: Qt.Key_Backspace,
    0x26: Qt.Key_Up, 0x28: Qt.Key_Down,
    0x21: Qt.Key_PageUp, 0x22: Qt.Key_PageDown,
    0x24: Qt.Key_Home, 0x23: Qt.Key_End,
    0xDB: Qt.Key_BracketLeft, 0xDD: Qt.Key_BracketRight,
    0xBC: Qt.Key_Comma, 0xBE: Qt.Key_Period,
}
for _ch in "CEJKORVZ":
    FEED_KEY_NAMES[ord(_ch)] = getattr(Qt, "Key_" + _ch)

# 偷瞄 + 书页时归我们的键：翻页与逐行滚动。这些键以前在偷瞄里算"别的输入"，
# 一按就退出偷瞄——想翻页反而把窗口收了，于是"按空格把 ce 打破了"。
BOOK_KEY_NAMES = {
    0x20: "space", 0x21: "pageup", 0x22: "pagedown",
    0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down",
    # 真人 2026-11-05：「ce 模式 cd 翻页不该打破模式」。c/d 也是书页键：
    # 不列在这儿，偷瞄时按一下就会落到最后那条"其他键 → 退出偷瞄"上。
    0x43: "c", 0x44: "d",
    # 真人 2026-11-12：偷瞄里 e = 统计开关、t = 目录/书签/划线、q = 暂放/恢复滚轮，
    # 全都"不打破 ce 状态"（同 c/d 的道理：不列进来就落到"其他键 → 退出偷瞄"）。
    0x45: "e", 0x54: "t", 0x51: "q",
}

# 窗口内的 Qt 键 → 复习键名。窗口内这一套走 keyPressEvent，不经过任何钩子：
# 窗口不是当前活动窗口就收不到，所以不会妨碍你在别的软件里打字。
# 空格/回车在窗口内**永远**是翻面键（不翻面就没法用）；设置项只管"偷瞄时要不要全局捕获"。
REVIEW_KEY_FROM_QT = {
    Qt.Key_Space: "space", Qt.Key_Return: "enter", Qt.Key_Enter: "enter",
    Qt.Key_U: "u", Qt.Key_R: "r", Qt.Key_Escape: "esc",
    Qt.Key_1: "1", Qt.Key_2: "2", Qt.Key_3: "3", Qt.Key_4: "4",
}
# Anki 的 nextReviews 里有 U+2066/U+2069 这类不可见控制符（`<10 分` 的双向隔离符），
# 某些字体会渲染成方框——显示前一律剔掉。
REVIEW_TEXT_JUNK = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")

# 评分键的名字：Anki 按张数变（学习步/FSRS 下可能只有 2 个）
REVIEW_BUTTON_LABELS = {
    1: ["重来"],
    2: ["重来", "良好"],
    3: ["重来", "良好", "容易"],
    4: ["重来", "困难", "良好", "容易"],
}


_LRESULT = ctypes.c_ssize_t
_HOOKPROC = ctypes.WINFUNCTYPE(_LRESULT, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)  # WPARAM/LPARAM
_user32 = ctypes.windll.user32
_user32.SetWindowsHookExW.restype = ctypes.c_void_p
_user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
_user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
_user32.CallNextHookEx.restype = _LRESULT


class AnkiWorker(QThread):
    """AnkiConnect 调用的私有线程（常驻 + 队列串行）。

    实测：每个 `gui*` 动作固定 ~60ms——AnkiConnect 必须把它丢回 Anki 自己的主线程执行。
    放在主线程上做就是一卡一卡：2.5 秒对一次账＝每 2.5 秒冻 60ms，进牌组那一串调用
    更是一口气堵 0.7 秒。这里换成一条常驻线程串行执行（**串行**是为了保证评分顺序：
    绝不并发去答两张卡），结果用队列信号送回主线程，界面一个字节都不用等。
    """

    done = pyqtSignal(int, object)
    failed = pyqtSignal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._queue = queue.Queue()
        self._stopping = False
        self.setObjectName("anki-worker")

    def submit(self, task_id, fn):
        self._queue.put((task_id, fn))

    def stop(self):
        self._stopping = True
        self._queue.put((None, None))

    def run(self):
        while not self._stopping:
            task_id, fn = self._queue.get()
            if task_id is None:
                break
            try:
                result = fn()
            except Exception as e:                      # 异常类型（AnkiBusy 等）原样送回主线程判定
                try:
                    self.failed.emit(task_id, e)
                except Exception:
                    pass
            else:
                try:
                    self.done.emit(task_id, result)
                except Exception:
                    pass


class GlobalInputHook:
    """**偷瞄模式专用**的全局输入钩子：滚轮翻页（吞掉，底下应用不滚），
    右键/中键/侧键与按键退出（放行），左键放行且不退出（偷瞄时要能照常点工作窗口）。

    只有一个层是全局的——**偷瞄（Ctrl+E）那一层**。窗口内的交互键（老板键 Ctrl+D、
    内容键 Ctrl+Alt+A / Ctrl+Alt+D、卡片交互键）一律走 Qt 自己的窗口内机制，钩子只在
    偷瞄期间装着；偷瞄中当前页是卡片时，卡片交互键也由这里全局捕获（可以不聚焦窗口背）。

    钩子装在 Qt 主线程上——Qt 的事件循环本来就在取消息，低级钩子的回调正好在其中
    触发。回调里只发 Qt 队列信号（QueuedConnection），绝不在钩子里直接翻页。"""

    def __init__(self, owner):
        self.owner = owner
        self._mouse_hook = None
        self._keyboard_hook = None
        self._peek_vk = None
        self._peek_mods = set()
        # 回调对象必须一直活着，被 GC 的钩子回调会直接崩掉进程
        self._mouse_proc = _HOOKPROC(self._on_mouse)
        self._keyboard_proc = _HOOKPROC(self._on_keyboard)

    def install(self, peek_key_text):
        self.uninstall()
        self._peek_vk, self._peek_mods = parse_hotkey_vk(peek_key_text)
        try:
            self._mouse_hook = _user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, None, 0)
            self._keyboard_hook = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._keyboard_proc, None, 0)
        except Exception as e:
            print(f"偷瞄模式钩子安装失败: {e}")
            self.uninstall()
        if not (self._mouse_hook and self._keyboard_hook):
            self.uninstall()
            return False
        return True

    def uninstall(self):
        for name in ("_mouse_hook", "_keyboard_hook"):
            handle = getattr(self, name, None)
            if handle:
                _user32.UnhookWindowsHookEx(handle)
                setattr(self, name, None)

    # Ctrl / Alt / Win（含左右键）。按着这些的键是组合键，一个都不归我们。
    _MOD_VKS = (0x11, 0xA2, 0xA3, 0x12, 0xA0, 0xA1, 0x5B, 0x5C)

    def _modifiers_down(self):
        """Ctrl / Alt / Win 按着没有（Shift 不算：shift+字母仍然是那个字母）。"""
        try:
            return any(_user32.GetAsyncKeyState(int(v)) & 0x8000 for v in self._MOD_VKS)
        except Exception:
            return False

    def _matches_peek_key(self, vk_code):
        if self._peek_vk is None or vk_code != self._peek_vk:
            return False
        for mod in self._peek_mods:
            if not (_user32.GetAsyncKeyState(mod) & 0x8000):
                return False
        return True

    def _on_mouse(self, n_code, w_param, l_param):
        try:
            if n_code >= 0 and self.owner.peek_mode:
                message = int(w_param)
                if message == WM_MOUSEWHEEL:
                    info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    if (getattr(self.owner, "is_popup_open", False)
                            or getattr(self.owner, "is_settings_open", False)
                            or getattr(self.owner, "peek_menu_open", False)
                            or getattr(self.owner, "peek_wheel_over_panel", lambda x, y: False)(info.pt.x, info.pt.y)):
                        return _user32.CallNextHookEx(None, n_code, w_param, l_param)
                    if not getattr(self.owner, "peek_wheel_captured", True):
                        # 偷瞄里按过 q（暂放滚轮）：这一下还给系统，底下应用照常滚
                        return _user32.CallNextHookEx(None, n_code, w_param, l_param)
                    info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                    self.owner.peek_wheel_signal.emit(delta)
                    return 1  # 吞掉滚轮：底下应用不滚，这里翻页
                if message in PEEK_MENU_MESSAGES:
                    info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    if self.owner.peek_point_inside(info.pt.x, info.pt.y):
                        if not getattr(self.owner, "peek_menu_open", False):
                            self.owner.peek_menu_signal.emit(int(info.pt.x), int(info.pt.y))
                        # 窗口里的右键归菜单：既不退出偷瞄，也别让下面的程序收到这一下
                        return 1
                if message in MOUSE_EXIT_MESSAGES:
                    self.owner.peek_exit_signal.emit("click")
                    return 0  # 窗口外的右键/中键：退出，并把这次点击放行给下面的应用
                if message in TASKBAR_CLICK_MESSAGES:
                    info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    if point_on_taskbar(info.pt.x, info.pt.y):
                        self.owner.peek_exit_signal.emit("点到了任务栏")
                        return 0  # 点击照常给任务栏，书页上收
                # 其它左键（含双击、含点标题栏/边框）：既不退出也不吞，直接放行
        except Exception:
            pass
        return _user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _on_keyboard(self, n_code, w_param, l_param):
        try:
            if n_code >= 0 and int(w_param) in (WM_KEYDOWN, WM_SYSKEYDOWN):
                info = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if self.owner.peek_mode:
                    if getattr(self.owner, "peek_menu_open", False):
                        # 菜单开着：这一下按键是给菜单的（Esc 关菜单、方向键选条目），
                        # 不能顺手把偷瞄也退了
                        return _user32.CallNextHookEx(None, n_code, w_param, l_param)
                    if getattr(self.owner, "peek_panel_open", False) and int(info.vkCode) == 0x1B:
                        # 统计/目录面板开着：Esc 只收面板，不退偷瞄（同菜单的待遇）。
                        # 面板不持焦点，放行会把 Esc 漏给当前应用（可能误关别人的东西），所以吞掉。
                        self.owner.peek_panel_close_signal.emit()
                        return 1
                    if self._matches_peek_key(int(info.vkCode)):
                        self.owner.peek_exit_signal.emit("peek_key")
                        return 1  # 偷瞄期间这个键归我们，别落到当前应用上
                    if self._modifiers_down():
                        # 按着 Ctrl/Alt/Win 的组合键不归我们：那是热键或别人的快捷键。
                        # 以前偷瞄里按 ctrl+c 会被当成 c=下一个社区 吞掉，ctrl+alt+f
                        # 还会顺带触发 f=上一个板块（和窗口里那个坑是同一个）。
                        return _user32.CallNextHookEx(None, n_code, w_param, l_param)
                    # 偷瞄这一层是全局的：当前页是卡片时，卡片交互键也在这里捕获——
                    # 不聚焦窗口也能翻面/评分（这是"ce 全局"的含义），而且不退出偷瞄。
                    if self.owner.peek_captures_review_keys():
                        name = REVIEW_KEY_NAMES.get(int(info.vkCode))
                        if name and name != "esc" and (
                                self.owner.review_swallow_all() or name in REVIEW_KEY_NAMES_MIN):
                            self.owner.review_key_signal.emit(name)
                            return 1
                    if self.owner.peek_captures_feed_keys():
                        # 偷瞄着看社区页时，c/v/e/z/j/k/空格… 这些是**我们自己的快捷键**：
                        # 收下来交给主线程（窗口不聚焦也能用），并不收起窗口。
                        # 以前这里一律"任意键 → 退出偷瞄"，按一下 C 窗口就没了。
                        fk = FEED_KEY_NAMES.get(int(info.vkCode))
                        if fk is not None:
                            self.owner.feed_key_signal.emit(int(fk))
                            return 1
                    if self.owner.peek_captures_book_keys():
                        # 偷瞄着看书：翻页键和方向键也是我们自己的，收了交给主线程，
                        # 窗口不聚焦也能翻，而且不退出偷瞄。
                        bk = BOOK_KEY_NAMES.get(int(info.vkCode))
                        if bk is not None:
                            self.owner.book_key_signal.emit(bk)
                            return 1
                    self.owner.peek_exit_signal.emit("key")
                    return 0  # 其他按键放行（也退出偷瞄）
        except Exception:
            pass
        return _user32.CallNextHookEx(None, n_code, w_param, l_param)


# ================= 辅助类：绘制背景和角标 =================
class CornerFrame(QFrame):
    """融景模式下那两道角标（左上、右下）。

    角标只在**鼠标凑近那个角**的时候才画出来：融景模式下这四道杠是屏幕上唯一的边界记号，
    一直画着等于在别人眼前钉了两个点（真人 2026-10-23：「角标在鼠标移到附近的时候才显示」）。
    判断靠一条 120ms 的定时器读鼠标位置——鼠标事件都被子控件（正文区）接走了，
    在这儿等 MouseMove 是等不到的。`CORNER_HOVER` 是"附近"的半径，各角各算各的。
    """
    CORNER_HOVER = 90         # 鼠标离这个角不超过这么多像素，就画这个角的标

    def __init__(self, parent=None):
        super().__init__(parent)
        self.is_auto_mode = False
        self.draw_corners = True          # 设置里的「显示角标」：关掉就是彻底干净的一页
        self.corner_color = QColor(128, 128, 128, 200)
        self.auto_bg_fill = QColor(0, 0, 0, 2)
        self.solid_bg = False             # 实色档：背景就是这个颜色，alpha 255
        self._hot = (False, False)        # (左上, 右下)：鼠标是不是凑到那个角附近了
        self._hot_timer = QTimer(self)
        self._hot_timer.setInterval(120)
        self._hot_timer.timeout.connect(self._poll_hot_corners)

    def set_mode(self, auto_mode):
        self.is_auto_mode = auto_mode
        self._sync_hot_timer()
        self.update()

    def _bg_alpha(self):
        """实色档 255（一点都不透），原来的融景档 2（几乎全透，只剩桌面颜色在压着）。"""
        return 255 if self.solid_bg else 2

    def set_solid_bg(self, enable):
        enable = bool(enable)
        if enable == self.solid_bg:
            return
        self.solid_bg = enable
        self.auto_bg_fill.setAlpha(self._bg_alpha())
        if self.is_auto_mode:
            self.update()

    def set_auto_bg_color(self, color):
        self.auto_bg_fill = QColor(color)
        self.auto_bg_fill.setAlpha(self._bg_alpha())
        if self.is_auto_mode:
            self.update()

    def set_draw_corners(self, enable):
        self.draw_corners = bool(enable)
        self._sync_hot_timer()
        self.update()

    def _sync_hot_timer(self):
        """只有"融景模式 + 开着角标"才需要盯着鼠标；其余时候一条定时器都不留。"""
        want = bool(self.is_auto_mode and self.draw_corners)
        try:
            if want and not self._hot_timer.isActive():
                self._hot_timer.start()
            elif not want and self._hot_timer.isActive():
                self._hot_timer.stop()
                if self._hot != (False, False):
                    self._hot = (False, False)
                    self.update()
        except Exception:
            pass

    def _cursor_local(self):
        """鼠标在本控件里的坐标（探针直接替换这个函数就能验"凑近才显示"）。"""
        return self.mapFromGlobal(QCursor.pos())

    def _corners_at(self, x, y):
        """(左上, 右下)：鼠标在窗口里、并且离那个角不超过 CORNER_HOVER。"""
        w, h = self.width(), self.height()
        if not (0 <= x <= w and 0 <= y <= h):
            return (False, False)
        r = self.CORNER_HOVER
        return (x <= r and y <= r, w - x <= r and h - y <= r)

    def _poll_hot_corners(self):
        try:
            p = self._cursor_local()
        except Exception:
            return
        if p is None:
            return
        hot = self._corners_at(int(p.x()), int(p.y()))
        if hot != self._hot:
            self._hot = hot
            self.update()

    def paintEvent(self, event):
        if not self.is_auto_mode:
            super().paintEvent(event)
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), self.auto_bg_fill)

        top_left, bottom_right = self._hot
        if self.height() > 20 and self.draw_corners and (top_left or bottom_right):
            painter.setPen(QPen(self.corner_color, 3))
            w, h = self.width(), self.height()
            length = 15
            if top_left:
                painter.drawLine(0, 0, length, 0)
                painter.drawLine(0, 0, 0, length)
            if bottom_right:
                painter.drawLine(w, h, w - length, h)
                painter.drawLine(w, h, w, h - length)


class ReaderTextEdit(QTextEdit):
    """正文区控件：鼠标能拖选，但光标永远是箭头，不长成"输入框"的样子。

    Qt 只要文本可选中（TextSelectableByMouse）就会在鼠标移动/进入/聚焦时把 viewport 的光标
    设成 I 形，所以每个可能被它改回来的入口之后都要把想要的形状压回去。
    想要的形状可临时换：右下角缩放区给缩放光标、中键拖动给移动光标。"""

    _pin_shape = Qt.ArrowCursor
    _PIN_EVENTS = (QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                   QEvent.MouseButtonDblClick, QEvent.HoverMove, QEvent.Enter, QEvent.FocusIn)

    def set_pinned_cursor(self, shape):
        self._pin_shape = shape
        self._pin_cursor()

    def _pin_cursor(self):
        viewport = self.viewport()
        if viewport.cursor().shape() != self._pin_shape:
            viewport.setCursor(self._pin_shape)

    def event(self, event):
        result = super().event(event)
        if event.type() in self._PIN_EVENTS:
            self._pin_cursor()
        return result

    # 换文本、换交互标志、改只读也会让 Qt 重设光标，一并压回去
    def setPlainText(self, text):
        # 铺新文本前先把「当前字符格式」清空：上一次铺进正文区的可能是社区页（第一段就是
        # **加粗的帖子标题**）或背诵卡片，光标正停在那种字符上，它的 charFormat 会被 Qt
        # 带给整页新文本——真人看到的就是"进 CAF 再退出，正文全变成黑体加粗，像帖子标题"。
        # 字体那三层（控件/文档默认/字符）都可能是对的，所以只在字体上做文章的修法都治不住它。
        try:
            self.setCurrentCharFormat(QTextCharFormat())
        except Exception:
            pass
        super().setPlainText(text)
        self._pin_cursor()

    def setTextInteractionFlags(self, flags):
        super().setTextInteractionFlags(flags)
        self._pin_cursor()

    def setReadOnly(self, read_only):
        super().setReadOnly(read_only)
        self._pin_cursor()


# ================= 独立窗口：本地书架 =================
class ShelfRowDelegate(QStyledItemDelegate):
    """书架的一行：书名左对齐，**百分比和「上次读」右对齐**各占一列。

    为什么自己画：Qt 的单列 item 没有"列对齐"这回事，用空格或 `\t` 凑右对齐，在非等宽
    字体下永远差几像素（中文一个字符宽、数字半个宽）。所以自己量三段宽度、贴右边缘画。
    顺便把 `sizeHint` 的宽度压到 10——宽度提示不上去，横向滚动条就没有撑开它的理由。
    """

    PAD = 10        # 行首行尾留白
    PCT_W = 52      # 百分比列最宽（放得下 "100%"）
    WHEN_W = 84     # 时间列最宽（放得下 "2026-03-02"）
    GAP = 8         # 百分比与时间之间的空隙

    def row_rects(self, rect, fm, pct_txt, when_txt):
        """三段矩形：书名 | 百分比 | 时间。后两段贴右边缘，右边缘对齐。"""
        inner = QRect(rect).adjusted(self.PAD, 0, -self.PAD, 0)
        when_w = min(self.WHEN_W, max(30, fm.horizontalAdvance(when_txt) + 6))
        pct_w = min(self.PCT_W, max(34, fm.horizontalAdvance(pct_txt) + 6))
        when_rect = QRect(inner.right() - when_w + 1, inner.top(), when_w, inner.height())
        pct_rect = QRect(when_rect.left() - self.GAP - pct_w, inner.top(),
                         pct_w, inner.height())
        title_w = max(24, pct_rect.left() - inner.left() - self.GAP)
        title_rect = QRect(inner.left(), inner.top(), title_w, inner.height())
        return title_rect, pct_rect, when_rect

    def elide_title(self, fm, title, width):
        return fm.elidedText(str(title or ""), Qt.ElideMiddle, max(12, int(width)))

    @staticmethod
    def tail_texts(book):
        pct = book.get("pct")
        return ("--" if pct is None else "%d%%" % int(round(pct))), str(book.get("when") or "")

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        block = QStyleOptionViewItem(opt)
        block.text = ""                     # 背景/选中态交给样式，文字全部自己画
        style.drawControl(QStyle.CE_ItemViewItem, block, painter, widget)

        book = index.data(Qt.UserRole)
        if not isinstance(book, dict):
            return
        fm = opt.fontMetrics
        pct_txt, when_txt = self.tail_texts(book)
        title_rect, pct_rect, when_rect = self.row_rects(opt.rect, fm, pct_txt, when_txt)
        title = self.elide_title(fm, book.get("title"), title_rect.width())

        selected = bool(opt.state & QStyle.State_Selected)
        base = opt.palette.color(QPalette.HighlightedText if selected else QPalette.Text)
        dim = QColor(base)
        dim.setAlpha(180)                   # 进度/时间比书名淡一档，但仍然是正文颜色系的
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(base)
        painter.drawText(title_rect, Qt.AlignLeft | Qt.AlignVCenter, title)
        painter.setPen(dim)
        painter.drawText(pct_rect, Qt.AlignRight | Qt.AlignVCenter, pct_txt)
        painter.drawText(when_rect, Qt.AlignRight | Qt.AlignVCenter, when_txt)
        painter.restore()

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setWidth(10)                  # 宽度提示压到最小：内容再长也撑不出横向滚动条
        return size


class LocalShelfDialog(QDialog):
    """📚 本地书架：一列书 + 各自读到百分之几。

    书架不另存一份"书架表"：书从哪来 = 读过的那几本（local_book_positions）
    加上 books/ 目录里扔着的文件；进度 = 上次读到第几个字 / 全书多少字。
    好处是删掉文件它自己就消失，不存在两套账对不上的情况。
    """

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.win = window
        self.books = []
        self.selected = None
        self._scan = None
        keep_above_page(self)           # 正文页是常驻顶层，书架得压在它上面
        self.setWindowTitle("📚 本地书架")
        self.resize(560, 580)
        self.setStyleSheet(DARK_STYLESHEET + SETTINGS_QSS)
        self.initUI()
        self.reload()

    def initUI(self):
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("🔍 搜书名")
        self.search.textChanged.connect(self.refill)
        top.addWidget(self.search)
        btn_pick = QPushButton("📂 打开…")
        btn_pick.clicked.connect(self.pick_file)
        top.addWidget(btn_pick)
        btn_refresh = QPushButton("🔄 刷新")
        btn_refresh.clicked.connect(self.reload)
        top.addWidget(btn_refresh)
        layout.addLayout(top)

        self.list_widget = QListWidget()
        # 书名再长也不许出横向滚动条：一行放不下就把书名中间省略（进度、日期必须留着）
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_widget.setTextElideMode(Qt.ElideRight)
        self.list_widget.setItemDelegate(ShelfRowDelegate(self.list_widget))
        self.list_widget.itemDoubleClicked.connect(self.on_activate)
        layout.addWidget(self.list_widget)

        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        bottom = QHBoxLayout()
        btn_forget = QPushButton("移出书架")
        btn_forget.clicked.connect(self.forget_selected)
        bottom.addWidget(btn_forget)
        # 导出口就在「移出书架」旁边：选中哪本就导哪本的划线和书签
        # （阅读统计挪到书页右键菜单了，这里腾出来的位置给导出）
        btn_export = QPushButton("📤 导出笔记")
        btn_export.setToolTip("把选中那本的划线 / 书签导成 Markdown（和书放同一个目录）")
        btn_export.clicked.connect(self.export_selected)
        bottom.addWidget(btn_export)
        bottom.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.reject)
        bottom.addWidget(btn_close)
        layout.addLayout(bottom)

    # --- 数据 ---
    def reload(self):
        self.books = self.win.shelf_books()
        self.refill()
        # 没有字数的那几本，让主窗口后台读一遍（读完从信号里回来）
        self.win.scan_shelf_totals([(b["key"], b["path"]) for b in self.books
                                    if not b.get("total")])

    def refresh_from_config(self):
        """后台把字数算回来了：重读一遍账，列表原地刷新。"""
        self.books = self.win.shelf_books()
        self.refill()

    def refill(self, *_):
        needle = (self.search.text() or "").strip().lower()
        rows = [b for b in self.books if not needle or needle in b["title"].lower()]
        self.list_widget.clear()
        for b in rows:
            item = QListWidgetItem(str(b.get("title") or ""))
            item.setData(Qt.UserRole, b)
            item.setToolTip("\n".join(x for x in (b["title"], b["path"], b.get("tip", "")) if x))
            self.list_widget.addItem(item)
        self.setWindowTitle("📚 本地书架（%d 本）" % len(self.books))
        if not rows:
            self.hint.setText("书架是空的：右键「打开本地书籍」读一本就会出现在这里，"
                              "也可以把 txt / epub 放进 books/ 目录。")
        else:
            pending = sum(1 for b in rows if not b.get("total"))
            tip = "双击接着读；每本书的进度各记各的。"
            if pending:
                tip += "（%d 本还在算字数）" % pending
            self.hint.setText(tip)

    def current_book(self):
        item = self.list_widget.currentItem()
        return item.data(Qt.UserRole) if item else None

    def on_activate(self, item):
        b = item.data(Qt.UserRole)
        if b:
            self.selected = b
            self.accept()

    def pick_file(self):
        options = QFileDialog.Options() | QFileDialog.DontUseNativeDialog
        path, _ = QFileDialog.getOpenFileName(
            self, "选择书籍文件", "",
            "书籍 (*.txt *.epub *.md);;纯文本 (*.txt *.md);;EPUB (*.epub);;All Files (*)",
            options=options)
        if path:
            self.selected = {"path": path}
            self.accept()

    def export_selected(self):
        """导出选中那本的划线笔记（没选就提示，不去猜"当前打开的那本"）。"""
        b = self.current_book()
        if not b:
            QMessageBox.information(self, "导出笔记", "先在列表里选一本书。")
            return None
        return self.win.export_annotations_for(b.get("path") or "", title=b.get("title"))

    def open_stats(self):
        """书架进统计页：选中哪本就先看哪本，没选的看全部（和右键菜单同一条路）。"""
        return self.win.open_reading_stats(self.current_book(), use_current=False)

    def forget_selected(self):
        b = self.current_book()
        if not b:
            return
        self.win.forget_book(b["path"])
        self.reload()


# ================= 独立窗口：本地书籍目录（epub） =================
# ================= 独立窗口：阅读统计 =================
# 统计页自己的配色：在全局深色主题上补 tab / 表格 / 卡片这一套（不动别处的界面）
STATS_STYLESHEET = DARK_STYLESHEET + """
    QTabWidget::pane { border: 1px solid #3c3c3c; border-radius: 8px; top: -1px; }
    QTabBar::tab { background: #333333; color: #b8b8b8; padding: 7px 18px; border: 1px solid #3c3c3c;
                   border-bottom: none; border-top-left-radius: 7px; border-top-right-radius: 7px;
                   margin-right: 3px; }
    QTabBar::tab:selected { background: #3f3f3f; color: #ffffff; }
    QTabBar::tab:hover { background: #3a3a3a; }
    QTableWidget { background-color: #2f2f2f; color: #dddddd; border: 1px solid #3c3c3c;
                   border-radius: 8px; }
    QTableWidget::item { padding: 4px 8px; }
    QTableWidget::item:selected { background-color: #505050; color: #ffffff; }
    QHeaderView::section { background-color: #3a3a3a; color: #cfcfcf; border: none; padding: 6px; }
    QPushButton[seg="true"] { background: #343434; color: #c0c0c0; border: 1px solid #414141;
                              border-radius: 7px; padding: 5px 13px; font-size: 12px; }
    QPushButton[seg="true"]:hover { background: #3d3d3d; }
    QPushButton[seg="true"]:checked { background: #5f9b6d; color: #101a12;
                                      border-color: #6fa86f; font-weight: 600; }
"""
def fmt_words(n):
    """字数按中文习惯缩写：12345 → 1.2 万字。"""
    try:
        n = int(round(float(n or 0)))
    except (TypeError, ValueError):
        n = 0
    if n >= 10000:
        return "%.1f 万字" % (n / 10000.0)
    return "%d 字" % n


class StatsKpi(QFrame):
    """一块指标卡：小标题 + 大数字 + 一行补充说明。六块拼成概览那一页。"""

    def __init__(self, title="", value="", sub="", parent=None):
        super().__init__(parent)
        self.setStyleSheet("QFrame { background-color: #343434; border-radius: 10px; }")
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(3)
        self.title_label = QLabel(title)
        self.title_label.setStyleSheet("color: #9a9a9a; font-size: 12px;")
        self.value_label = QLabel(value)
        self.value_label.setStyleSheet("color: #f2f2f2; font-size: 22px; font-weight: 600;")
        self.sub_label = QLabel(sub)
        self.sub_label.setStyleSheet("color: #8d8d8d; font-size: 11px;")
        self.sub_label.setWordWrap(True)
        for w in (self.title_label, self.value_label, self.sub_label):
            box.addWidget(w)
        box.addStretch(1)

    def set_values(self, title=None, value=None, sub=None):
        if title is not None:
            self.title_label.setText(title)
        if value is not None:
            self.value_label.setText(value)
        if sub is not None:
            self.sub_label.setText(sub)


class StatsBars(QWidget):
    """柱子图：一根一格（按天或按月），越高读得越久；鼠标停上去看具体时长。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.points = []                  # [(短标签, 秒, 原始键)]
        self._rects = []
        self.setMinimumHeight(104)
        self.setMouseTracking(True)

    def set_points(self, points):
        self.points = list(points or [])
        self._rects = []
        self.update()

    @staticmethod
    def _row(item):
        label = str(item[0]) if len(item) > 0 else ""
        sec = float(item[1] or 0) if len(item) > 1 else 0.0
        raw = str(item[2]) if len(item) > 2 else label
        return label, sec, raw

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        width, height = self.width(), self.height()
        self._rects = []
        if not self.points:
            painter.setPen(QColor("#777777"))
            painter.drawText(self.rect(), Qt.AlignCenter, "这个窗口里还没有记录：读几分钟就会长出来")
            return
        count = len(self.points)
        gap = 6 if count <= 20 else 2
        bar_w = max(2, int((width - gap * max(0, count - 1)) / float(count)))
        top, base = 18, height - 22
        peak = max([self._row(item)[1] for item in self.points] + [60.0])
        font = painter.font()
        font.setPointSize(7)
        painter.setFont(font)
        for i, item in enumerate(self.points):
            label, sec, raw = self._row(item)
            x = i * (bar_w + gap)
            ratio = min(1.0, sec / peak)
            bar_h = max(2, int((base - top) * ratio) if sec else 2)
            if not sec:
                colour = QColor("#3a3a3a")
            elif sec >= peak:
                colour = QColor("#7dc98f")
            else:
                colour = QColor("#4a8a5c")
            painter.setPen(Qt.NoPen)
            painter.setBrush(colour)
            painter.drawRoundedRect(QRect(x, base - bar_h, bar_w, bar_h), 3, 3)
            self._rects.append((QRect(x, top, max(bar_w, 3), base - top + 8), label, sec, raw))
            if count <= 10 or i % 3 == 0 or i == count - 1:
                painter.setPen(QColor("#8a8a8a"))
                painter.drawText(QRect(x - 12, base + 3, bar_w + 24, 14),
                                 Qt.AlignHCenter | Qt.AlignTop, label)
        font.setPointSize(8)
        painter.setFont(font)
        painter.setPen(QColor("#6a6a6a"))
        painter.drawText(QRect(0, 0, width, 13), Qt.AlignLeft | Qt.AlignTop,
                         "最高 %s" % reading_stats.fmt_duration(peak))

    def mouseMoveEvent(self, event):
        for rect, label, sec, raw in self._rects:
            if rect.contains(event.pos()):
                text = "%s · %s" % (raw, reading_stats.fmt_duration(sec) if sec else "没读")
                QToolTip.showText(event.globalPos(), text, self)
                return
        QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        QToolTip.hideText()
        super().leaveEvent(event)


class StatsHeatmap(QWidget):
    """日历热力图：一列一周、一行一个周几，颜色深浅 = 那天读了几分钟（和 GitHub 一个意思）。"""

    CELL = 13
    GAP = 3
    TOP = 18          # 上面留给月份标签
    LEFT = 34         # 左边留给「周日 / 周三 / 周六」
    LEVELS = ((0, "#2f2f2f"), (600, "#2e5339"), (1800, "#3f7a4f"),
              (3600, "#5aa46d"), (7200, "#7dc98f"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cols = []
        self.setMouseTracking(True)
        self.setMinimumHeight(self.TOP + 7 * (self.CELL + self.GAP) + 26)

    def set_cols(self, cols):
        self.cols = list(cols or [])
        self.setMinimumWidth(self.LEFT + max(1, len(self.cols)) * (self.CELL + self.GAP) + 8)
        self.update()

    def colour_for(self, sec):
        colour = QColor(self.LEVELS[0][1])
        for limit, hexv in self.LEVELS[1:]:
            if (sec or 0) >= limit:
                colour = QColor(hexv)
        return colour

    def cell_rect(self, col, row):
        return QRect(self.LEFT + col * (self.CELL + self.GAP),
                     self.TOP + row * (self.CELL + self.GAP), self.CELL, self.CELL)

    def cell_at(self, pos):
        """鼠标落在哪一格：返回 (日期, 秒数)，没落在格子上就是 None。"""
        col = (pos.x() - self.LEFT) // (self.CELL + self.GAP)
        row = (pos.y() - self.TOP) // (self.CELL + self.GAP)
        if 0 <= col < len(self.cols) and 0 <= row < 7:
            cell = self.cols[col][row]
            if cell:
                return cell
        return None

    def mouseMoveEvent(self, event):
        cell = self.cell_at(event.pos())
        if cell:
            self.setToolTip("%s · %s" % (cell[0], reading_stats.fmt_duration(cell[1])
                                         if cell[1] else "没读"))
        else:
            self.setToolTip("")
        super().mouseMoveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if not self.cols:
            painter.setPen(QColor("#777777"))
            painter.drawText(self.rect(), Qt.AlignCenter, "还没有阅读记录")
            return
        font = painter.font()
        font.setPointSize(8)
        painter.setFont(font)
        painter.setPen(QColor("#8a8a8a"))
        for col, label in reading_stats.month_marks(self.cols):
            painter.drawText(QRect(self.LEFT + col * (self.CELL + self.GAP), 0, 48, 15),
                             Qt.AlignLeft | Qt.AlignVCenter, label)
        for row, name in ((0, "周日"), (3, "周三"), (6, "周六")):
            painter.drawText(QRect(0, self.TOP + row * (self.CELL + self.GAP) - 2,
                                   self.LEFT - 5, 16),
                             Qt.AlignRight | Qt.AlignVCenter, name)
        painter.setPen(Qt.NoPen)
        for ci, col in enumerate(self.cols):
            for ri, cell in enumerate(col):
                if not cell:
                    continue
                painter.setBrush(self.colour_for(cell[1]))
                painter.drawRoundedRect(self.cell_rect(ci, ri), 2, 2)
        # 图例：少 → 多
        legend_y = self.TOP + 7 * (self.CELL + self.GAP) + 6
        painter.setPen(QColor("#8a8a8a"))
        painter.drawText(QRect(0, legend_y, 40, 14), Qt.AlignLeft | Qt.AlignVCenter, "少")
        for i, (_limit, hexv) in enumerate(self.LEVELS):
            painter.setBrush(QColor(hexv))
            painter.drawRoundedRect(QRect(self.LEFT + i * (self.CELL + 4), legend_y + 1,
                                          self.CELL, self.CELL), 2, 2)
        painter.setPen(QColor("#8a8a8a"))
        painter.drawText(QRect(self.LEFT + len(self.LEVELS) * (self.CELL + 4) + 6, legend_y, 30, 14),
                         Qt.AlignLeft | Qt.AlignVCenter, "多")


class SessionBarDelegate(QStyledItemDelegate):
    """会话表第一列：一条极简的场内时间线（绿 = 在读，灰空 = 歇着）。

    一眼能看出"这场读了两小时，中间歇过两回"，不用点开。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def set_rows(self, rows):
        self.rows = list(rows or [])

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        row = index.row()
        if row < 0 or row >= len(self.rows):
            return
        s = self.rows[row]
        if not isinstance(s, dict):
            return
        rect = option.rect.adjusted(7, 0, -7, 0)
        if rect.width() < 10:
            return
        h = 9
        y = rect.center().y() - h // 2
        start, end = reading_stats.session_span(s)   # 尾巴已剪：结束 = 最后一次在读
        if end - start < 1.0:
            return
        span = end - start
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#3d3d3d"))
        painter.drawRoundedRect(QRect(rect.left(), y, rect.width(), h), 4, 4)
        painter.setBrush(QColor("#6fa86f"))
        for a, b in reading_stats.active_intervals(s):
            left = rect.left() + int((a - start) / span * rect.width())
            wide = max(2, int((b - a) / span * rect.width()))
            wide = min(wide, rect.right() - left + 1)
            if wide > 0:
                painter.drawRoundedRect(QRect(left, y, wide, h), 2, 2)
        painter.restore()

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setWidth(150)
        return size


class SessionTimeline(QWidget):
    """一场的细时间线：横轴是真时间，绿条 = 在读，灰段 = 歇着（并标出歇了多久）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.session_ = None
        self.setMinimumHeight(108)
        self.setMouseTracking(True)
        self._hover_x = -1

    def set_session(self, s):
        self.session_ = s if isinstance(s, dict) else None
        self._hover_x = -1
        self.setToolTip("")
        self.update()

    def _geom(self):
        rect = self.rect().adjusted(16, 30, -16, -22)
        return rect

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        s = self.session_
        if not self.session_ or not reading_stats.active_intervals(s):
            p.setPen(QPen(QColor("#7c7c7c")))
            p.drawText(self.rect(), Qt.AlignCenter,
                       "选中上面的一场，这里画出它中间歇了多久。" if s is None else
                       "这一场没有细粒度记录（旧账本），只有总时长。")
            return
        ivs = reading_stats.active_intervals(s)
        start, end = reading_stats.session_span(s)
        if end <= start:
            start, end = ivs[0][0], ivs[-1][1]
        span = max(1.0, end - start)
        sec = float(s.get("sec") or 0)
        gaps = reading_stats.session_gaps(s)
        rect = self._geom()
        bar_y = rect.top() + 4
        bar_h = 14
        # 标题：21:03 → 22:41 · 在读 1 小时 12 分 · 歇了 25 分（2 次）
        head = "%s → %s · 在读 %s" % (
            reading_stats.fmt_clock(start), reading_stats.fmt_clock(end),
            reading_stats.fmt_duration(sec))
        if gaps:
            head += " · 歇了 %s（%d 次）" % (
                reading_stats.fmt_gap(sum(g[1] for g in gaps)), len(gaps))
        p.setPen(QPen(QColor("#d8d8d8")))
        p.drawText(QRect(16, 8, self.width() - 32, 18), Qt.AlignLeft | Qt.AlignVCenter, head)
        # 底条
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#3a3a3a"))
        p.drawRoundedRect(QRect(rect.left(), bar_y, rect.width(), bar_h), 5, 5)
        # 在读的段
        p.setBrush(QColor("#6fa86f"))
        for a, b in ivs:
            left = rect.left() + int((a - start) / span * rect.width())
            wide = max(2, int((b - a) / span * rect.width()))
            wide = min(wide, rect.right() - left + 1)
            if wide > 0:
                p.drawRoundedRect(QRect(left, bar_y, wide, bar_h), 3, 3)
        # 空隙：画一道浅色竖线 + 时长（够宽才写字）
        p.setPen(QPen(QColor("#9a9a9a"), 1, Qt.DashLine))
        fm = QFontMetrics(self.font())
        for off, dur in gaps:
            gx = rect.left() + int(off / span * rect.width())
            p.drawLine(gx, bar_y - 3, gx, bar_y + bar_h + 3)
            label = "歇 %s" % reading_stats.fmt_gap(dur)
            if fm.width(label) + 6 < span and 0 < gx < rect.right() - 40:
                p.setPen(QPen(QColor("#9a9a9a")))
                p.drawText(gx + 3, bar_y + bar_h + 14, label)
                p.setPen(QPen(QColor("#9a9a9a"), 1, Qt.DashLine))
        # 时间刻度：两头的"开始 / 结束"写死（这一场到底从几点读到几点），
        # 中间的整点刻度只当参考，靠近两头就不画了，免得糊成一团。
        p.setPen(QPen(QColor("#8a8a8a")))
        step = 3600 if span > 3 * 3600 else (1800 if span > 3600 else 600)
        tick = int(start // step) * step + step
        start_lbl = reading_stats.fmt_clock(start)
        end_lbl = reading_stats.fmt_clock(end)
        start_w = fm.width(start_lbl)
        end_w = fm.width(end_lbl)
        label_y = bar_y + bar_h + 4
        while tick < end:
            tx = rect.left() + int((tick - start) / span * rect.width())
            p.drawLine(tx, bar_y + bar_h, tx, bar_y + bar_h + 4)
            if (tx - 10 > rect.left() + start_w + 6
                    and tx + 34 < rect.right() - end_w - 6):
                p.drawText(tx + 2, label_y + 13, reading_stats.fmt_clock(tick))
            tick += step
        p.setPen(QPen(QColor("#cfcfcf")))
        p.drawText(QRect(rect.left(), label_y, start_w + 2, 14),
                   Qt.AlignLeft | Qt.AlignVCenter, start_lbl)
        p.drawText(QRect(rect.right() - end_w - 1, label_y, end_w + 1, 14),
                   Qt.AlignRight | Qt.AlignVCenter, end_lbl)

    def _time_at(self, x):
        s = self.session_
        ivs = reading_stats.active_intervals(s) if s else []
        if not ivs:
            return None, None, None
        rect = self._geom()
        if rect.width() <= 0:
            return None, None, None
        start, end = reading_stats.session_span(s)
        if end <= start:
            start, end = ivs[0][0], ivs[-1][1]
        span = max(1.0, end - start)
        ts = start + max(0.0, min(1.0, (x - rect.left()) / float(rect.width()))) * span
        for off, dur in reading_stats.session_gaps(s):
            g0 = start + off
            if g0 <= ts < g0 + dur:
                return ts, "gap", dur
        return ts, "read", 0

    def mouseMoveEvent(self, ev):
        ts, kind, dur = self._time_at(ev.x())
        if ts is None:
            return
        if kind == "gap":
            text = "%s · 歇了 %s" % (reading_stats.fmt_clock(ts), reading_stats.fmt_gap(dur))
        else:
            text = "%s · 在读" % reading_stats.fmt_clock(ts)
        QToolTip.showText(ev.globalPos(), text, self)
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev):
        QToolTip.hideText()
        super().leaveEvent(ev)


class DayTimeline(QWidget):
    """今天一整条：00:00–24:00，5 分钟一格，绿得越实读得越久。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.slots = []
        self.day = ""
        self.setMinimumHeight(78)
        self.setMouseTracking(True)

    def set_day(self, slots, day=""):
        self.slots = list(slots or [])
        self.day = day or ""
        self.update()

    def _cell_rect(self):
        return self.rect().adjusted(16, 8, -16, -20)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = self._cell_rect()
        if not self.slots or rect.width() < 20:
            p.setPen(QPen(QColor("#7c7c7c")))
            p.drawText(self.rect(), Qt.AlignCenter, "今天还没有记录。")
            return
        n = len(self.slots)
        gap = 0 if rect.width() / n >= 3.0 else 1
        cell_w = max(1.0, rect.width() / float(n))
        h = 20
        y = rect.top() + 6
        level = [QColor("#3a3a3a"), QColor("#42563f"), QColor("#4c6f4b"),
                 QColor("#5b8b58"), QColor("#6fa86f")]
        p.setPen(Qt.NoPen)
        for i, sec in enumerate(self.slots):
            frac = min(1.0, float(sec) / float(reading_stats.SLOT_SEC))
            if frac <= 0:
                idx = 0
            elif frac < 0.34:
                idx = 1
            elif frac < 0.67:
                idx = 2
            elif frac < 0.99:
                idx = 3
            else:
                idx = 4
            p.setBrush(level[idx])
            left = rect.left() + i * cell_w
            wide = max(1.0, cell_w - gap)
            p.drawRect(QRect(int(left), y, int(wide) or 1, h))
        # 刻度：每 3 小时一根
        p.setPen(QPen(QColor("#8a8a8a")))
        for hour in range(0, 25, 3):
            x = rect.left() + int(hour / 24.0 * rect.width())
            p.drawLine(x, y + h, x, y + h + 4)
            label = "%02d" % hour
            p.drawText(x + 2, y + h + 16, label)

    def mouseMoveEvent(self, ev):
        rect = self._cell_rect()
        if self.slots and rect.width() > 0 and ev.x() >= rect.left():
            n = len(self.slots)
            cell = int(max(0, min(n - 1, (ev.x() - rect.left()) / float(rect.width()) * n)))
            sec = float(self.slots[cell])
            slot = int(reading_stats.SLOT_SEC)
            a = cell * slot
            span = "%02d:%02d–%02d:%02d" % (a // 3600, (a % 3600) // 60,
                                            (a + slot) // 3600, ((a + slot) % 3600) // 60)
            if sec <= 0:
                text = "%s · 没在读" % span
            elif sec >= slot - 1:
                text = "%s · 一直在读" % span
            else:
                text = "%s · 读了 %s" % (span, reading_stats.fmt_gap(sec))
            QToolTip.showText(ev.globalPos(), text, self)
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev):
        QToolTip.hideText()
        super().leaveEvent(ev)


class StatsSegments(QWidget):
    """分段开关：今天 / 本周 / 本月 / 全部。整页跟着它变。"""

    changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current = reading_stats.default_range()      # 默认「本周」
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(3)
        self.buttons = {}
        for key, label in reading_stats.RANGES:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setProperty("seg", True)
            btn.setChecked(key == self.current)
            btn.clicked.connect(lambda _=False, k=key: self.pick(k))
            box.addWidget(btn)
            self.buttons[key] = btn

    def pick(self, key):
        """用户点的；同一个不重复发信号。"""
        if key == self.current or key not in self.buttons:
            return
        self.set_current(key)
        self.changed.emit(key)

    def set_current(self, key):
        if key not in self.buttons:
            return
        self.current = key
        for k, btn in self.buttons.items():
            btn.setChecked(k == key)


class ShareBarDelegate(QStyledItemDelegate):
    """书籍榜的「占比」列：一条横条 + 百分比。"""

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        try:
            pct = max(0.0, min(100.0, float(index.data(Qt.UserRole) or 0)))
        except (TypeError, ValueError):
            pct = 0.0
        rect = option.rect.adjusted(9, 0, -9, 0)
        if rect.width() < 40:
            return
        track_w = int(rect.width() * 0.58)
        h = 8
        y = rect.center().y() - h // 2
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#3d3d3d"))
        painter.drawRoundedRect(QRect(rect.left(), y, track_w, h), 4, 4)
        if pct > 0:
            painter.setBrush(QColor("#6fa86f"))
            painter.drawRoundedRect(QRect(rect.left(), y, max(3, int(track_w * pct / 100.0)), h), 4, 4)
        painter.setPen(QColor("#b8b8b8"))
        painter.drawText(QRect(rect.left() + track_w + 7, rect.top(),
                               rect.width() - track_w - 7, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter, "%.0f%%" % pct)
        painter.restore()


class ReadingStatsDialog(QDialog):
    """阅读统计页：选中一本书就看那本，没选书就是全部（多一个「书籍」榜）。"""

    def __init__(self, window, book=None, parent=None):
        super().__init__(parent)
        self.win = window
        self.book = book if isinstance(book, dict) else None
        self.data = reading_stats.normalize(getattr(window, "stats_data", None) or {})
        self.range_key = reading_stats.default_range()   # 今天 / 本周 / 本月 / 全部，默认本周
        keep_above_page(self)           # 不然统计页会被正文页盖住（使用者报过）
        self.setStyleSheet(STATS_STYLESHEET)
        self.setWindowTitle("📊 阅读统计")
        self.setWindowFlag(Qt.MSWindowsFixedSizeDialogHint, False)
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, True)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(680, 460)
        self.resize(900, 660)
        self._build()
        self.refresh()

    # ---------------- 数据 ----------------
    def _book_key(self):
        if not self.book:
            return ""
        key = self.book.get("key") or ""
        if not key:
            key = self.win.book_pos_key(self.book.get("path") or "")
        return str(key or "")

    def _title_of(self, key):
        book = (self.data.get("books") or {}).get(str(key)) or {}
        return book.get("title") or str(key or "")

    def _book_view(self):
        return reading_stats.book_view(self.data, self._book_key(),
                                       total=self.book.get("total") or 0,
                                       pos=self.book.get("pos") or 0)

    # ---------------- 界面 ----------------
    def _build(self):
        box = QVBoxLayout(self)
        box.setContentsMargins(18, 16, 18, 14)
        box.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(8)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title_label = QLabel("")
        self.title_label.setWordWrap(True)
        self.title_label.setMaximumHeight(52)
        self.title_label.setMinimumWidth(0)
        self.title_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title_label.setStyleSheet("color:#f2f2f2; font-size:19px; font-weight:600;")
        self.sub_label = QLabel("")
        self.sub_label.setWordWrap(True)
        self.sub_label.setMaximumHeight(36)
        self.sub_label.setMinimumWidth(0)
        self.sub_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.sub_label.setStyleSheet("color:#9a9a9a; font-size:12px;")
        titles.addWidget(self.title_label)
        titles.addWidget(self.sub_label)
        head.addLayout(titles, 1)
        self.segments = StatsSegments()
        self.segments.changed.connect(self._on_range_changed)
        head.addWidget(self.segments)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        head.addWidget(self.btn_refresh)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)
        head.addWidget(btn_close)
        box.addLayout(head)

        self.tabs = QTabWidget()
        box.addWidget(self.tabs, 1)

        # --- 概览 ---
        self.overview_page = QWidget()
        ov = QVBoxLayout(self.overview_page)
        ov.setContentsMargins(2, 10, 2, 8)
        ov.setSpacing(12)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.cards = []
        for i in range(6):
            card = StatsKpi()
            self.cards.append(card)
            grid.addWidget(card, i // 3, i % 3)
        ov.addLayout(grid)

        self.progress_label = QLabel("")
        self.progress_label.setStyleSheet("color:#c8c8c8; font-size:12px;")
        ov.addWidget(self.progress_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setStyleSheet(
            "QProgressBar { background:#3a3a3a; border:none; border-radius:4px; }"
            "QProgressBar::chunk { background:#5aa46d; border-radius:4px; }")
        ov.addWidget(self.progress_bar)

        self.chart_title = QLabel("")
        self.chart_title.setStyleSheet("color:#9a9a9a; font-size:12px;")
        ov.addWidget(self.chart_title)
        self.chart_stack = QStackedWidget()
        self.day_timeline = DayTimeline()
        self.bars = StatsBars()
        self.chart_stack.addWidget(self.day_timeline)
        self.chart_stack.addWidget(self.bars)
        ov.addWidget(self.chart_stack, 1)
        self.tabs.addTab(self.overview_page, "概览")

        # --- 热力图 ---
        self.heat_page = QWidget()
        hp = QVBoxLayout(self.heat_page)
        hp.setContentsMargins(2, 10, 2, 8)
        self.heat = StatsHeatmap()
        heat_scroll = QScrollArea()
        heat_scroll.setWidgetResizable(True)
        heat_scroll.setFrameShape(QFrame.NoFrame)
        heat_scroll.setWidget(self.heat)
        hp.addWidget(heat_scroll, 1)
        hint = QLabel("颜色越深，那天读得越久；鼠标停在格子上看具体时长。")
        hint.setStyleSheet("color:#8a8a8a; font-size:11px;")
        hp.addWidget(hint)
        self.tabs.addTab(self.heat_page, "热力图")

        # --- 会话 ---
        self.session_page = QWidget()
        sp = QVBoxLayout(self.session_page)
        sp.setContentsMargins(2, 10, 2, 8)
        self.session_table = self._make_table(["活跃", "开始", "时长", "字数", "速度", "书名"])
        self.session_bar = SessionBarDelegate(self.session_table)
        self.session_table.setItemDelegateForColumn(0, self.session_bar)
        self.session_table.setColumnWidth(0, 150)
        sp.addWidget(self.session_table, 1)
        self.session_timeline = SessionTimeline()
        sp.addWidget(self.session_timeline)
        self.session_rows = []
        self.session_table.itemSelectionChanged.connect(self._on_session_pick)
        self.tabs.addTab(self.session_page, "会话")

        # --- 书籍榜（只有全局模式有）---
        self.book_page = None
        self.book_table = None
        if not self.book:
            self.book_page = QWidget()
            bp = QVBoxLayout(self.book_page)
            bp.setContentsMargins(2, 10, 2, 8)
            self.book_table = self._make_table(
                ["书名", "占比", "时长", "字数", "速度", "在读天数", "累计"])
            self.book_share = ShareBarDelegate(self.book_table)
            self.book_table.setItemDelegateForColumn(1, self.book_share)
            self.book_table.setColumnWidth(1, 132)
            bp.addWidget(self.book_table)
            self.tabs.addTab(self.book_page, "书籍")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._on_tab_changed(self.tabs.currentIndex())

    def _make_table(self, headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setHighlightSections(False)
        table.verticalHeader().setDefaultSectionSize(30)
        return table

    def _fill_table(self, table, headers, rows, right_cols=()):
        """往表里灌数据；没数据就留一行说明，别让用户对着空表发呆。"""
        table.clearSpans()
        table.setRowCount(max(1, len(rows)))
        if not rows:
            table.setSpan(0, 0, 1, len(headers))
            item = QTableWidgetItem("还没有记录：读几分钟，这里就会长出来。")
            item.setForeground(QColor("#8a8a8a"))
            table.setItem(0, 0, item)
            return
        for i, values in enumerate(rows):
            for c, text in enumerate(values):
                item = QTableWidgetItem(str(text))
                if c in right_cols:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(i, c, item)

    # ---------------- 刷新 ----------------
    def refresh(self):
        self.data = reading_stats.normalize(getattr(self.win, "stats_data", None) or {})
        key = self._book_key() if self.book else ""
        st = reading_stats.range_stats(self.data, self.range_key, key)
        self._refresh_head(st)
        self._refresh_cards(st)
        self._fill_chart(key)
        self._fill_sessions()
        self._fill_books()
        self.heat.set_cols(reading_stats.heatmap(self.data, 53, key))

    def _on_range_changed(self, key):
        self.range_key = key
        self.refresh()

    def _on_tab_changed(self, index):
        """热力图永远是近 53 周，那一页不需要窗口开关。"""
        self.segments.setVisible(self.tabs.tabText(index) != "热力图")

    def _refresh_head(self, st):
        if self.book:
            view = self._book_view()
            title = self.book.get("title") or os.path.splitext(
                os.path.basename(self.book.get("path") or ""))[0]
            self.setWindowTitle("📊 %s · 阅读统计" % title)
            self.title_label.setText(title)
            self.title_label.setToolTip(title)
            self.sub_label.setText("%s · 这本书累计 %s（%d 天）· 连续 %d 天" % (
                st["label"], reading_stats.fmt_duration(view["sec"]),
                view["active_days"], view["streak"]))
        else:
            ov = reading_stats.overview(self.data)
            self.setWindowTitle("📊 阅读统计 · 全部书籍")
            self.title_label.setText("全部书籍")
            self.sub_label.setText("%s · 累计 %s · 连续 %d 天" % (
                st["label"], reading_stats.fmt_duration(ov["sec"]), ov["streak"]))

    def _streak(self):
        if self.book:
            return self._book_view()["streak"]
        return reading_stats.overview(self.data)["streak"]

    def _refresh_cards(self, st):
        name = dict(reading_stats.RANGES)[self.range_key]
        if st["prev_sec"] > 0:
            delta_sub = "对比上期 %s" % reading_stats.fmt_delta(st["delta"])
        else:
            delta_sub = "上一期没有记录"
        rows = [
            ("%s时长" % name, reading_stats.fmt_duration(st["sec"]), delta_sub),
            ("%s字数" % name, fmt_words(st["chars"]), "%d 天在读" % st["days"]),
            ("速度", reading_stats.fmt_speed(st["speed"]), "字数 ÷ 在读时长"),
            ("场次", "%d 场" % st["sessions"],
             "平均每场 %s" % (reading_stats.fmt_duration(st["avg_session"])
                          if st["sessions"] else "--")),
            ("最好的一天", st["best_day"][5:] if st["best_day"] else "--",
             reading_stats.fmt_duration(st["best_sec"]) if st["best_sec"] else "这个窗口还没读"),
            ("连续阅读", "%d 天" % self._streak(), "跨窗口的全局数"),
        ]
        for card, (t, v, s) in zip(self.cards, rows):
            card.set_values(t, v, s)

        if self.book:
            view = self._book_view()
            if view["total"]:
                self.progress_label.setText("进度 %s（已读 %s / 共 %s，这本书的总进度，不随窗口变）" % (
                    "%.1f%%" % view["pct"], fmt_words(view["pos"]), fmt_words(view["total"])))
                self.progress_label.setVisible(True)
                self.progress_bar.setVisible(True)
                self.progress_bar.setRange(0, 1000)
                self.progress_bar.setValue(int(max(0.0, min(100.0, view["pct"])) * 10))
            else:
                self.progress_label.setText("这本书的字数还没算出来，进度暂时空着")
                self.progress_label.setVisible(True)
                self.progress_bar.setVisible(False)
        else:
            self.progress_label.setVisible(False)
            self.progress_bar.setVisible(False)

    def _fill_chart(self, key):
        info = reading_stats.range_points(self.data, self.range_key, key)
        self.chart_title.setText(info["caption"])
        if info["kind"] == "slot":
            self.day_timeline.set_day(info["slots"], reading_stats.day_key())
            self.chart_stack.setCurrentWidget(self.day_timeline)
        else:
            self.bars.set_points(info["points"])
            self.chart_stack.setCurrentWidget(self.bars)

    def _session_tip(self, s):
        """会话的悬停详情：开始 / 结束 / 跨度 / 在读（含中断）/ 字数 / 书名。"""
        start = float(s.get("start") or 0)
        end = reading_stats.session_span(s)[1] or start
        sec = float(s.get("sec") or 0)
        chars = float(s.get("chars") or 0)
        gaps = reading_stats.session_gaps(s)
        lines = [
            "开始  " + reading_stats.fmt_stamp(start),
            "结束  " + reading_stats.fmt_stamp(end),
            "跨度  " + reading_stats.fmt_duration(end - start),
            "在读  " + reading_stats.fmt_duration(sec),
        ]
        if gaps:
            lines[-1] += "（中间歇了 %s，共 %d 次，最长 %s）" % (
                reading_stats.fmt_gap(sum(g[1] for g in gaps)), len(gaps),
                reading_stats.fmt_gap(max(g[1] for g in gaps)))
        tail = reading_stats.session_tail(s)
        if tail >= 60:                       # 收场前那段沉默：不算场内，但别瞒着
            lines.append("收场前静了 " + reading_stats.fmt_gap(tail) + "（不算场内）")
        speed = (chars / (sec / 60.0)) if sec >= 10 else 0.0
        lines.append("字数  %s · %s" % (fmt_words(chars), reading_stats.fmt_speed(speed)))
        lines.append("书名  " + (s.get("title") or self._title_of(s.get("k"))))
        return "\n".join(lines)

    def _fill_sessions(self):
        key = self._book_key() if self.book else ""
        groups = reading_stats.group_sessions(self.data, self.range_key, key)
        rows = []
        for day, weekday, items in groups[:60]:
            total = sum(float(s.get("sec") or 0) for s in items)
            rows.append(("head", "%s %s · %d 场 · 合计 %s" % (
                day[5:], weekday, len(items), reading_stats.fmt_duration(total))))
            for s in items:
                rows.append(("row", s))
        table = self.session_table
        table.clearSpans()
        table.setRowCount(max(1, len(rows)))
        if not rows:
            table.setSpan(0, 0, 1, 6)
            item = QTableWidgetItem("这个窗口里还没有记录：切到「全部」看看，或者读几分钟。")
            item.setForeground(QColor("#8a8a8a"))
            table.setItem(0, 0, item)
            table.setRowHeight(0, 30)
            self.session_rows = []
            self.session_bar.set_rows([])
            self.session_timeline.set_session(None)
            return
        bar_rows = []
        first_pick = None
        for i, (kind, payload) in enumerate(rows):
            if kind == "head":
                bar_rows.append(None)
                item = QTableWidgetItem(payload)
                item.setForeground(QColor("#8fae94"))
                item.setFlags(Qt.ItemIsEnabled)
                font = item.font()
                font.setBold(True)
                item.setFont(font)
                table.setItem(i, 0, item)
                table.setSpan(i, 0, 1, 6)
                table.setRowHeight(i, 26)
                continue
            s = payload
            bar_rows.append(s)
            sec = float(s.get("sec") or 0)
            chars = float(s.get("chars") or 0)
            speed = (chars / (sec / 60.0)) if sec >= 10 else 0.0
            values = ["", reading_stats.fmt_full(s.get("start")),
                      reading_stats.fmt_duration(sec), fmt_words(chars),
                      reading_stats.fmt_speed(speed),
                      s.get("title") or self._title_of(s.get("k"))]
            tip = self._session_tip(s)
            for c, text in enumerate(values):
                cell = QTableWidgetItem(str(text))
                if c in (2, 3, 4):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                cell.setToolTip(tip)
                table.setItem(i, c, cell)
            table.setRowHeight(i, 30)
            if first_pick is None:
                first_pick = i
        self.session_rows = bar_rows
        self.session_bar.set_rows(bar_rows)
        if first_pick is None:
            self.session_timeline.set_session(None)
        else:
            table.selectRow(first_pick)
            self.session_timeline.set_session(bar_rows[first_pick])

    def _on_session_pick(self):
        row = self.session_table.currentRow()
        rows = getattr(self, "session_rows", []) or []
        picked = rows[row] if 0 <= row < len(rows) else None
        self.session_timeline.set_session(picked if isinstance(picked, dict) else None)

    def _fill_books(self):
        if self.book_table is None:
            return
        name = dict(reading_stats.RANGES)[self.range_key]
        self.book_table.setHorizontalHeaderLabels(
            ["书名", "占比", "%s时长" % name, "字数", "速度", "在读天数", "累计"])
        rows = reading_stats.books_in_range(self.data, self.range_key)
        table = self.book_table
        table.clearSpans()
        table.setRowCount(max(1, len(rows)))
        if not rows:
            table.setSpan(0, 0, 1, 7)
            item = QTableWidgetItem("这个窗口里还没有记录。")
            item.setForeground(QColor("#8a8a8a"))
            table.setItem(0, 0, item)
            return
        for i, r in enumerate(rows):
            values = [r["title"], "", reading_stats.fmt_duration(r["sec"]),
                      fmt_words(r["chars"]), reading_stats.fmt_speed(r["speed"]),
                      "%d 天" % r["days"], reading_stats.fmt_duration(r["total_sec"])]
            for c, text in enumerate(values):
                cell = QTableWidgetItem(str(text))
                if c in (2, 3, 4, 5, 6):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(i, c, cell)
            table.item(i, 1).setData(Qt.UserRole, r["share"])
            table.item(i, 0).setToolTip("%s · 占这个窗口 %.0f%%（累计 %s）" % (
                r["title"], r["share"], reading_stats.fmt_duration(r["total_sec"])))


class ReadingMarksDialog(QDialog):
    """目录 / 书签 / 划线 三合一：双击跳转、右键删除、划线页可导出。"""

    def __init__(self, window, initial_tab=0):
        super().__init__(window)
        self.win = window
        self.jump_offset = None
        keep_above_page(self)
        self.setWindowTitle("📑 目录 / 书签 / 划线")
        self.resize(540, 640)
        self.setStyleSheet(DARK_STYLESHEET)

        layout = QVBoxLayout()
        self.tabs = QTabWidget()
        self.toc_list = self._make_list()
        self.toc_list.setStyleSheet("QListWidget::item:selected { background:#3d5945; color:#f1fff4; }")
        self.bookmark_list = self._make_list()
        self.highlight_list = self._make_list()
        self.tabs.addTab(self.toc_list, "目录")
        self.tabs.addTab(self.bookmark_list, "书签")
        self.tabs.addTab(self.highlight_list, "划线")
        self.tabs.setCurrentIndex(max(0, min(2, int(initial_tab))))
        layout.addWidget(self.tabs)

        bottom = QHBoxLayout()
        export_btn = QPushButton("📤 导出划线笔记 (Markdown)")
        export_btn.clicked.connect(self.on_export)
        bottom.addWidget(export_btn)
        hint = QLabel("双击跳转 · 右键删除")
        hint.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bottom.addWidget(hint)
        layout.addLayout(bottom)
        self.setLayout(layout)
        self._current_toc_row = -1
        self._toc_center_timer = QTimer(self)
        self._toc_center_timer.setSingleShot(True)
        self._toc_center_timer.timeout.connect(lambda: self.sync_current_chapter(center=True))
        self._toc_follow_timer = QTimer(self)
        self._toc_follow_timer.setInterval(400)
        self._toc_follow_timer.timeout.connect(self.sync_current_chapter)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._toc_center_timer.start(0)    # 列表有了实际高度，居中才准确
        self._toc_follow_timer.start()

    def hideEvent(self, event):
        self._toc_center_timer.stop()
        self._toc_follow_timer.stop()
        super().hideEvent(event)

    def _on_tab_changed(self, index):
        if index == 0:
            self.sync_current_chapter(center=True)

    def sync_current_chapter(self, center=False):
        position = max(0, int(self.win.current_top_offset()))
        row, best_offset = -1, -1
        for i in range(self.toc_list.count()):
            data = self.toc_list.item(i).data(Qt.UserRole)
            if data and data[0] == "jump" and best_offset <= data[1] <= position:
                row, best_offset = i, data[1]
        if row != self._current_toc_row:
            if self._current_toc_row >= 0:
                old = self.toc_list.item(self._current_toc_row)
                if old is not None:
                    font = old.font()
                    font.setBold(False)
                    old.setFont(font)
                    old.setData(Qt.ForegroundRole, None)
                    old.setData(Qt.BackgroundRole, None)
                    old.setData(Qt.UserRole + 3, False)
            self._current_toc_row = row
            if row >= 0:
                current = self.toc_list.item(row)
                font = current.font()
                font.setBold(True)
                current.setFont(font)
                current.setForeground(QColor("#9fd4ac"))
                current.setBackground(QColor("#2e4333"))
                current.setData(Qt.UserRole + 3, True)
                self.toc_list.setCurrentItem(current)
            else:
                self.toc_list.clearSelection()
                self.toc_list.setCurrentRow(-1)
        if center and row >= 0 and self.tabs.currentIndex() == 0:
            current = self.toc_list.item(row)
            self.toc_list.setCurrentItem(current)
            self.toc_list.scrollToItem(current, QListWidget.PositionAtCenter)

    def _make_list(self):
        lst = QListWidget()
        lst.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # 长章节名不出横向滚动条
        lst.setTextElideMode(Qt.ElideRight)
        lst.itemDoubleClicked.connect(self.on_item_double_clicked)
        lst.setContextMenuPolicy(Qt.CustomContextMenu)
        lst.customContextMenuRequested.connect(self.on_context_menu)
        return lst

    def refresh(self):
        self.toc_list.clear()
        self._current_toc_row = -1
        for entry in (self.win.local_chapters or []):
            title, offset = entry[0], entry[1]
            level = int(entry[2]) if len(entry) > 2 else 1
            level = max(1, int(level or 1))
            # 层级用全角空格缩进（缩进宽度跟着页面边距走，导出时用的是原始标题，不受影响）
            item = QListWidgetItem("　" * (level - 1) + str(title).strip())
            item.setData(Qt.UserRole, ("jump", int(offset)))
            item.setData(Qt.UserRole + 2, level)
            item.setToolTip(str(title).strip() + (f"（第 {level} 级）" if level > 1 else ""))
            self.toc_list.addItem(item)
        if self.toc_list.count() == 0:
            self.toc_list.addItem(QListWidgetItem("（这本书没有章节目录，txt 常见）"))
        self.sync_current_chapter(center=self.isVisible())

        self.bookmark_list.clear()
        for bm in self.win.bookmarks_for_book():
            item = QListWidgetItem(f"🔖 {bm.get('chapter') or '正文'} · {bm.get('snippet', '')}")
            item.setData(Qt.UserRole, ("jump", int(bm.get("pos", 0))))
            item.setData(Qt.UserRole + 1, ("bookmark", bm.get("id")))
            item.setToolTip(f"{bm.get('created', '')}\n{bm.get('snippet', '')}")
            self.bookmark_list.addItem(item)
        if self.bookmark_list.count() == 0:
            self.bookmark_list.addItem(QListWidgetItem("（还没有书签：窗口里按 Ctrl+B 收藏本页）"))

        self.highlight_list.clear()
        for hl in self.win.highlights_for_book():
            text = " ".join(str(hl.get("text", "")).split())
            if len(text) > 42:
                text = text[:42] + "…"
            note = hl.get("note") or ""
            label = ("📝 " if note else "") + text + ("　（已失效）" if hl.get("orphan") else "")
            item = QListWidgetItem(label)
            item.setIcon(self.win.color_icon(hl.get("color", "yellow")))
            item.setData(Qt.UserRole, ("jump", int(hl.get("start", 0))))
            item.setData(Qt.UserRole + 1, ("highlight", hl.get("id")))
            item.setToolTip((f"笔记：{note}\n" if note else "") + str(hl.get("text", "")))
            self.highlight_list.addItem(item)
        if self.highlight_list.count() == 0:
            self.highlight_list.addItem(QListWidgetItem("（还没有划线：窗口里拖选文字，松手即成高亮）"))

    def on_item_double_clicked(self, item):
        data = item.data(Qt.UserRole)
        if not data:
            return
        kind, value = data
        if kind == "jump":
            self.jump_offset = int(value)
            self.accept()

    def on_context_menu(self, pos):
        lst = self.sender()
        item = lst.itemAt(pos)
        if not item:
            return
        tag = item.data(Qt.UserRole + 1)
        if not tag:
            return
        kind, ident = tag
        menu = QMenu(self)
        menu.addAction("📍 跳转到这里").triggered.connect(lambda: self.on_item_double_clicked(item))
        if kind == "bookmark":
            menu.addAction("🗑 删除书签").triggered.connect(
                lambda: (self.win.delete_bookmark(ident), self.refresh()))
        else:
            menu.addAction("🗑 删除划线").triggered.connect(
                lambda: (self.win.delete_highlight(ident), self.refresh()))
        modernize_menu(menu)
        menu.exec_(lst.mapToGlobal(pos))
        menu.deleteLater()

    def on_export(self):
        self.win.export_annotations()


# ================= 设置窗口 =================
class SettingsDialog(QDialog):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self.main_window = parent
        keep_above_page(self)
        self.original_opacity = self.config.get("opacity", 0.9)
        self.temp_text_color = self.config.get("text_color")
        self.temp_bg_color = self.config.get("bg_color")
        # 排版是"拖动即预览"：先把原值记下来，点取消要能退回去，否则取消等于偷偷保存
        self.original_typography = {
            key: self.config.get(key) for key in
            ("font_size", "font_family", "font_weight", "line_spacing", "paragraph_spacing",
             "page_margin_chars", "first_line_indent", "paragraph_indent",
             "feed_font_size", "feed_font_family", "feed_type_scheme")
            # 注意 **不包含 arrow_scroll_lines**（滚动行数）：它不是"排版预览"，
            # 屏幕上没有预览可退；以前点「取消」会把它悄悄改回旧值再落盘，
            # 表现出来就是"调了滚动行数没生效"（真人报过两次）。
        }

        self.cookie_edits = {}      # 这一轮贴/找到的 Cookie：点保存才写进 feed_auth.json
        self.auth_rows = {}
        self.source_checks = {}
        self.setWindowTitle("设置")
        self.resize(350, 560)
        self.setStyleSheet(DARK_STYLESHEET)
        self.initUI()

    def initUI(self):
        """设置页：左边一列分区，右边一组一张卡片。

        界面上只出现标签本身，解释一律进 tooltip（真人："不要把注释性语言当成前端展示语言"）。
        每组之间用一条细边卡片分开，一眼能看出哪几项是一回事；底部只留「取消 / 保存」。
        """
        self.setWindowTitle("设置")
        self.resize(790, 640)
        self.setMinimumSize(640, 500)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QWidget()
        body.setObjectName("settingsBody")
        body_row = QHBoxLayout(body)
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(0)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("navList")
        self.nav_list.setFixedWidth(150)
        self.nav_list.setFocusPolicy(Qt.NoFocus)
        self.nav_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.page_stack = QStackedWidget()
        self.page_stack.setObjectName("pageStack")
        body_row.addWidget(self.nav_list)
        body_row.addWidget(self.page_stack, 1)
        root.addWidget(body, 1)

        bar = QFrame()
        bar.setObjectName("footBar")
        bar_row = QHBoxLayout(bar)
        bar_row.setContentsMargins(16, 10, 16, 10)
        bar_row.setSpacing(10)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("保存")
        btn_save.setObjectName("primaryButton")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self.accept)
        bar_row.addStretch(1)
        bar_row.addWidget(btn_cancel)
        bar_row.addWidget(btn_save)
        root.addWidget(bar)

        self.build_pages()
        self.nav_list.currentRowChanged.connect(self.page_stack.setCurrentIndex)
        self.nav_list.setCurrentRow(0)
        self.on_auto_mode_toggled(self.check_auto_mode.isChecked())
        self.on_antishot_toggled(self.check_antishot.isChecked())

    # --- 版面构件（只在本对话框里用，所以不往上提） ---
    def new_page(self, title):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        holder = QWidget()
        holder.setObjectName("pageBody")
        col = QVBoxLayout(holder)
        col.setContentsMargins(18, 16, 18, 16)
        col.setSpacing(14)
        scroll.setWidget(holder)
        self.nav_list.addItem(QListWidgetItem(title))
        self.page_stack.addWidget(scroll)
        return col

    def new_card(self, col, title=""):
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 13, 16, 13)
        lay.setSpacing(9)
        if title:
            head = QLabel(title)
            head.setObjectName("cardTitle")
            lay.addWidget(head)
        col.addWidget(card)
        return lay

    def add_row(self, lay, label, widget, hint=""):
        row = QWidget()
        row.setObjectName("formRow")
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        name = QLabel(label)
        name.setObjectName("rowLabel")
        name.setFixedWidth(108)
        h.addWidget(name)
        h.addWidget(widget, 1)
        lay.addWidget(row)
        if hint:
            row.setToolTip(hint)
            name.setToolTip(hint)
            widget.setToolTip(hint)
        return row

    def add_wide(self, lay, widget, hint=""):
        lay.addWidget(widget)
        if hint:
            widget.setToolTip(hint)
        return widget

    def build_pages(self):
        self.build_page_read()
        self.build_page_window()
        self.build_page_keys()
        self.build_page_card()
        self.build_page_feed()
        self.build_page_ui()
        self.build_page_privacy()

    def build_page_read(self):
        col = self.new_page("阅读")

        lay = self.new_card(col, "文字")
        self.font_spin = QSpinBox()
        self.font_spin.setRange(BOOK_FONT_PX_MIN, BOOK_FONT_PX_MAX)
        self.font_spin.setSuffix(" px")
        self.font_spin.setValue(self.config.get("font_size"))
        self.font_spin.valueChanged.connect(self.on_font_change)
        self.add_row(lay, "字号", self.font_spin)

        self.font_combo = FontFamilyCombo()
        self.font_combo.setCurrentFont(QFont(self.config.get("font_family", "Microsoft YaHei")))
        self.font_combo.currentFontChanged.connect(self.on_font_change)
        self.add_row(lay, "字体", self.font_combo)

        self.weight_combo = QComboBox()
        for label, weight in (("常规", QFont.Normal), ("中等", QFont.Medium),
                              ("半粗", QFont.DemiBold), ("粗体", QFont.Bold)):
            self.weight_combo.addItem(label, weight)
        index = self.weight_combo.findData(self.config.get("font_weight", QFont.Normal))
        self.weight_combo.setCurrentIndex(max(0, index))
        self.weight_combo.currentIndexChanged.connect(self.on_font_change)
        self.add_row(lay, "字重", self.weight_combo,
                     "细笔画发虚时可选中等或半粗，立即预览；字体需包含对应字重。")

        lay = self.new_card(col, "排版")
        self.spacing_spin = QSpinBox()
        self.spacing_spin.setRange(LINE_SPACING_MIN, LINE_SPACING_MAX)
        self.spacing_spin.setSingleStep(5)
        self.spacing_spin.setSuffix(" %")
        self.spacing_spin.setValue(clamp_config_int(self.config, "line_spacing", LINE_SPACING_DEFAULT,
                                                    LINE_SPACING_MIN, LINE_SPACING_MAX))
        self.spacing_spin.valueChanged.connect(self.on_typography_change)
        self.add_row(lay, "行距", self.spacing_spin,
                     "行高相对字号的百分比。100% 是原始行距，150% 约等于一行字配半行空白。")

        self.para_spin = QSpinBox()
        self.para_spin.setRange(PARA_SPACING_MIN, PARA_SPACING_MAX)
        self.para_spin.setSingleStep(10)
        self.para_spin.setSuffix(" %")
        self.para_spin.setValue(clamp_config_int(self.config, "paragraph_spacing", 0,
                                                 PARA_SPACING_MIN, PARA_SPACING_MAX))
        self.para_spin.valueChanged.connect(self.on_typography_change)
        self.add_row(lay, "段间距", self.para_spin,
                     "段与段之间的额外空白，同样以行高为基准，0% 为原始效果。\n"
                     "若 txt 里每行都是硬换行，段间距会看起来像额外的行距。")

        self.margin_spin = QDoubleSpinBox()
        self.margin_spin.setRange(PAGE_MARGIN_MIN, PAGE_MARGIN_MAX)
        self.margin_spin.setSingleStep(0.1)
        self.margin_spin.setDecimals(2)
        self.margin_spin.setSuffix(" 字")
        initial_margin = (self.main_window.page_margin_chars() if self.main_window
                          else clamp_config_number(self.config, "page_margin_chars",
                                                  PAGE_MARGIN_DEFAULT,
                                                  PAGE_MARGIN_MIN, PAGE_MARGIN_MAX))
        self.margin_spin.setValue(initial_margin)
        self.margin_spin.valueChanged.connect(self.on_typography_change)
        self.add_row(lay, "页边距", self.margin_spin,
                     "文字四周的留白（上下左右相同），单位是「字」——1 字 = 一个全角空格宽，\n"
                     "随字号字体等比变化。窗口很窄时别设太大，会挤掉每行字数。")

        self.arrow_spin = QSpinBox()
        self.arrow_spin.setRange(1, ARROW_SCROLL_MAX)
        self.arrow_spin.setSuffix(" 行")
        self.arrow_spin.setValue(clamp_config_int(self.config, "arrow_scroll_lines",
                                                 ARROW_SCROLL_LINES, 1, ARROW_SCROLL_MAX))
        self.arrow_spin.valueChanged.connect(self.on_typography_change)
        self.add_row(lay, "滚动行数", self.arrow_spin,
                     "上下箭头和鼠标滚轮每次滚动的行数（滚轮转一格 = 这么多行）。\n"
                     "整页翻仍然由空格 / PageUp / PageDown / 左右箭头负责。")

        self.para_indent_check = QCheckBox("段落缩进")
        self.para_indent_check.setChecked(bool(self.config.get("paragraph_indent", True)))
        self.para_indent_check.toggled.connect(self.on_typography_change)
        self.add_wide(lay, self.para_indent_check,
                      "给每个自然段的第一行加缩进；标题（章节名、序、前言这类行）自动不缩进。\n"
                      "不想要缩进也可以把下面的「首行缩进」调到 0。")

        self.indent_spin = QDoubleSpinBox()
        self.indent_spin.setRange(FIRST_LINE_INDENT_MIN, FIRST_LINE_INDENT_MAX)
        self.indent_spin.setSingleStep(0.5)
        self.indent_spin.setDecimals(1)
        self.indent_spin.setSuffix(" 字")
        self.indent_spin.setValue(clamp_config_number(self.config, "first_line_indent",
                                                      FIRST_LINE_INDENT_DEFAULT,
                                                      FIRST_LINE_INDENT_MIN, FIRST_LINE_INDENT_MAX))
        self.indent_spin.valueChanged.connect(self.on_typography_change)
        self.add_row(lay, "首行缩进", self.indent_spin,
                     "缩进多少，1 字符 = 一个全角空格的宽度（随字号字体变化）。0 就是不缩进。")

        col.addStretch(1)

    def build_page_window(self):
        col = self.new_page("窗口")

        lay = self.new_card(col, "外观")
        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setRange(10, 100)
        self.opacity_slider.setValue(int(self.config.get("opacity") * 100))
        self.opacity_slider.valueChanged.connect(self.on_opacity_change)
        self.add_row(lay, "不透明度", self.opacity_slider)

        self.check_auto_mode = QCheckBox("自动挡")
        self.check_auto_mode.setChecked(self.config.get("auto_mode", False))
        self.check_auto_mode.toggled.connect(self.on_auto_mode_toggled)
        self.add_wide(lay, self.check_auto_mode,
                      "背景取窗口后方的颜色，字体颜色自动反转，窗口几乎隐形。\n"
                      "只在需要贴着别的窗口读的时候打开；关掉就是正常的深色底。")

        self.check_solid_bg = QCheckBox("背景用实色")
        self.check_solid_bg.setChecked(self.config.get("auto_bg_solid", False))
        self.check_solid_bg.setEnabled(self.check_auto_mode.isChecked())
        self.check_solid_bg.toggled.connect(self.on_solid_bg_toggled)
        self.add_wide(lay, self.check_solid_bg,
                      "自动挡的老档位几乎全透：桌面颜色压在上面，背后的窗口还看得见。\n"
                      "勾上这个，背景直接用采到的那个颜色、不透明，背后什么都看不见。")

        self.check_ghost_mode = QCheckBox("幽灵模式")
        self.check_ghost_mode.setChecked(self.config.get("ghost_mode", False))
        self.add_wide(lay, self.check_ghost_mode,
                      "鼠标移出窗口就淡到几乎透明，回来立刻恢复。")

        lay = self.new_card(col, "颜色")
        self.btn_text_color = QPushButton("选择文字颜色")
        self.btn_text_color.setStyleSheet(f"background-color: {self.temp_text_color};")
        self.btn_text_color.clicked.connect(self.pick_text_color)
        self.btn_bg_color = QPushButton("选择背景颜色")
        self.btn_bg_color.setStyleSheet(f"background-color: {self.temp_bg_color};")
        self.btn_bg_color.clicked.connect(self.pick_bg_color)
        color_row = QWidget()
        color_row.setObjectName("formRow")
        color_layout = QHBoxLayout(color_row)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(10)
        color_layout.addWidget(self.btn_text_color, 1)
        color_layout.addWidget(self.btn_bg_color, 1)
        self.add_row(lay, "配色", color_row)

        col.addStretch(1)

    def build_page_keys(self):
        col = self.new_page("快捷键")

        lay = self.new_card(col, "模式切换")
        self.boss_key_input = QLineEdit(self.config.get("boss_key", "Esc"))
        self.add_row(lay, "老板键", self.boss_key_input,
                     "显示/隐藏窗口。写法例如 Esc、ctrl+s、ctrl+alt+s。")

        self.peek_key_input = QLineEdit(self.config.get("peek_key", "ctrl+e"))
        self.add_row(lay, "偷瞄", self.peek_key_input,
                     "按这个键浮现书页，鼠标滚轮在任何位置都能翻页，\n"
                     "敲键盘 / 右键 / 中键则退出并藏回去；左键点击不退出。\n"
                     "热键本身不会被发给当前应用。")

        self.anki_key_input = QLineEdit(self.config.get("anki_key", "ctrl+alt+a"))
        self.add_row(lay, "卡片", self.anki_key_input,
                     "按这个键：书页换成 Anki 卡片（还是这本书的字体/字号/行距/页边距）。\n"
                     "再按一次退出，书回到原来那一页，阅读进度一个字节都不变。")

        self.feed_key_input = QLineEdit(self.config.get("feed_key", "ctrl+alt+f"))
        self.add_row(lay, "社区", self.feed_key_input,
                     "按这个键：书页换成社区统一流（知乎/V2EX/微博…所有来源都是同一种帖子）。\n"
                     "再按一次退出，书回到原来那一页，阅读进度一个字节都不变。")

        self.safe_key_input = QLineEdit(self.config.get("safe_key", "ctrl+alt+d"))
        self.add_row(lay, "安全文档", self.safe_key_input,
                     "有人凑过来看屏幕时按这个键，书页立刻换成一份预置的工作文档，\n"
                     "排版（字体/行距/页边距/窗口大小）和书页完全一致；\n"
                     "再按一次换回书，回到原来那一页。划线会一起隐藏。")

        self.solid_key_input = QLineEdit(self.config.get("solid_key", "ctrl+alt+b"))
        self.add_row(lay, "实色", self.solid_key_input,
                     "融景（自动配色）的「背景用实色」开关：按一下实色、再按一下回到几乎全透。\n"
                     "不在融景模式下按，只是把这项设置翻过来，切到融景时按新值走。")

        self.lowkey_key_input = QLineEdit(self.config.get("lowkey_key", "e"))
        self.add_row(lay, "无图", self.lowkey_key_input,
                     "社区页在有图/无图（低调显示）之间切换，当场生效，不用进设置再保存；\n"
                     "无图时只剩文字，图片的位置是一个 [图]。\n"
                     "写单个字母（例如 e）= 只在窗口里有焦点时生效；\n"
                     "写 ctrl+alt+l 这种组合 = 全局热键，窗口在后台也能按。")

        col.addStretch(1)

    def build_page_card(self):
        col = self.new_page("卡片")

        lay = self.new_card(col, "连接")
        deck_row = QWidget()
        deck_row.setObjectName("formRow")
        deck_layout = QHBoxLayout(deck_row)
        deck_layout.setContentsMargins(0, 0, 0, 0)
        deck_layout.setSpacing(8)
        self.anki_deck_input = QLineEdit(self.config.get("anki_deck", ""))
        self.anki_deck_input.setPlaceholderText("牌组名，例如 背诵")
        self.anki_deck_input.setToolTip("要背哪个牌组（子牌组会自动包含在内）。")
        btn_pick_deck = QPushButton("列出牌组…")
        btn_pick_deck.clicked.connect(self.pick_anki_deck)
        deck_layout.addWidget(self.anki_deck_input, 1)
        deck_layout.addWidget(btn_pick_deck)
        self.add_row(lay, "牌组", deck_row,
                     "从正在运行的 Anki 里读出牌组（带今日待复习张数）用右边这个按钮。")

        key_row = QWidget()
        key_row.setObjectName("formRow")
        key_layout = QHBoxLayout(key_row)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.setSpacing(8)
        self.anki_api_key_input = QLineEdit(self.config.get("anki_api_key", ""))
        self.anki_api_key_input.setPlaceholderText("留空 = AnkiConnect 没设 apiKey")
        self.anki_api_key_input.setEchoMode(QLineEdit.Password)
        btn_test_anki = QPushButton("测试连接")
        btn_test_anki.clicked.connect(self.test_anki_connection)
        key_layout.addWidget(self.anki_api_key_input, 1)
        key_layout.addWidget(btn_test_anki)
        self.add_row(lay, "AnkiConnect", key_row,
                     "AnkiConnect 配置里若设了 apiKey，填在这里；没设就留空。")

        lay = self.new_card(col, "行为")
        self.anki_swallow_check = QCheckBox("偷瞄时也捕获空格/回车")
        self.anki_swallow_check.setChecked(bool(self.config.get("anki_swallow_keys", True)))
        self.add_wide(lay, self.anki_swallow_check,
                      "偷瞄（Ctrl+E）那一层是全局的：勾上则空格/回车也归卡片（翻面/继续），\n"
                      "关掉则它们留给你手头的软件打字。窗口内不受影响。\n"
                      "评分键 1-4 一定捕获。")

        self.anki_conceal_check = QCheckBox("背诵时隐藏 Anki 窗口")
        self.anki_conceal_check.setChecked(bool(self.config.get("anki_conceal", True)))
        self.add_wide(lay, self.anki_conceal_check,
                      "Anki 自己的界面会从屏幕、Alt+Tab 和任务栏缩略图里消失，\n"
                      "答题全在这个窗口里完成；退出背诵时它会回到原处（不激活）。\n"
                      "藏起来≠隐身，别把两个窗口摆在同一块屏幕上。")

        col.addStretch(1)

    def build_page_feed(self):
        col = self.new_page("社区")

        lay = self.new_card(col, "版式")
        self.feed_font_check = QCheckBox("社区页用单独字体（会盖掉排版方案里的字体栈）")
        self.feed_font_check.setChecked(bool(self.config.get("feed_font_family")
                                             or self.config.get("feed_font_size")))
        self.feed_font_check.toggled.connect(self.on_feed_font_change)
        self.add_wide(lay, self.feed_font_check,
                      "不勾：字号和字体跟着「排版方案」走（灵犀 = MiSans 优先 → 雅黑，\n"
                      "DSH = 系统字体栈）。勾上：下面这两个值直接盖掉方案里的字体和字号，\n"
                      "方案只剩行高、段间距、标题阶梯、代码字号还在生效。")

        feed_font_row = QWidget()
        feed_font_row.setObjectName("formRow")
        feed_font_layout = QHBoxLayout(feed_font_row)
        feed_font_layout.setContentsMargins(0, 0, 0, 0)
        feed_font_layout.setSpacing(8)
        self.feed_font_spin = QSpinBox()
        self.feed_font_spin.setRange(BOOK_FONT_PX_MIN, BOOK_FONT_PX_MAX)
        self.feed_font_spin.setSuffix(" px")
        self.feed_font_spin.setValue(int(self.config.get("feed_font_size")
                                         or self.config.get("font_size") or BOOK_FONT_PX_DEFAULT))
        self.feed_font_spin.valueChanged.connect(self.on_feed_font_change)
        self.feed_font_combo = FontFamilyCombo()
        self.feed_font_combo.setCurrentFont(QFont(self.config.get("feed_font_family")
                                                  or self.config.get("font_family", "Microsoft YaHei")))
        self.feed_font_combo.currentFontChanged.connect(self.on_feed_font_change)
        feed_font_layout.addWidget(QLabel("字号"))
        feed_font_layout.addWidget(self.feed_font_spin)
        feed_font_layout.addWidget(self.feed_font_combo, 1)
        self.feed_font_row = feed_font_row
        feed_font_row.setEnabled(self.feed_font_check.isChecked())
        self.add_row(lay, "字号 / 字体", feed_font_row)

        try:
            _schemes = list(feed_mod.feed_scheme_names())
        except Exception:
            _schemes = [("lingxi", "灵犀"), ("dsh", "DSH Desktop"), ("classic", "经典")]
        self.feed_scheme_combo = QComboBox()
        for _key, _name in _schemes:
            self.feed_scheme_combo.addItem(_name, _key)
        try:
            _cur = feed_mod.feed_scheme_key(self.config)
        except Exception:
            _cur = "lingxi"
        for _i in range(self.feed_scheme_combo.count()):
            if self.feed_scheme_combo.itemData(_i) == _cur:
                self.feed_scheme_combo.setCurrentIndex(_i)
        self.feed_scheme_combo.currentIndexChanged.connect(self.on_feed_scheme_change)
        self.add_row(lay, "排版方案", self.feed_scheme_combo)

        lay = self.new_card(col, "来源")
        self.source_checks = {}
        try:
            import feed_sources as _feed_sources
            choices = list(getattr(_feed_sources, "SOURCE_CHOICES", ()))
        except Exception:
            choices = []
        want_on = self.config.get("feed_sources", None)
        want_on = {str(x) for x in want_on} if isinstance(want_on, list) else None
        grid_host = QWidget()
        grid_host.setObjectName("formRow")
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(6)
        for i, (key, label, _can) in enumerate(choices):
            cb = QCheckBox(label)
            cb.setChecked(key in want_on if want_on is not None else True)
            self.source_checks[key] = cb
            grid.addWidget(cb, i // 2, i % 2)
        self.add_wide(lay, grid_host,
                      "勾上的才在社区页里出现（[ ] 切换也只在勾上的之间轮）。\n"
                      "全不勾 = 只剩离线示例那一页（验版面用）。")

        lay = self.new_card(col, "登录")
        self.auth_rows = {}
        try:
            import feed_sources as _feed_sources
            _auth = _feed_sources.load_auth(_feed_sources.auth_path())
        except Exception:
            _auth = {}
        for key, label, can_auth in choices:
            if not can_auth:
                continue
            row = QWidget()
            row.setObjectName("formRow")
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(0, 0, 0, 0)
            row_lay.setSpacing(8)
            state = QLabel()
            state.setObjectName("stateLabel")
            btn = QPushButton("粘贴")
            btn.setObjectName("miniButton")
            btn.clicked.connect(lambda _c=False, k=key, lab=label: self.edit_cookie(k, lab))
            row_lay.addWidget(state, 1)
            row_lay.addWidget(btn)
            self.auth_rows[key] = state
            self.add_row(lay, label, row)
            self._refresh_auth_row(key)

        tools = QWidget()
        tools.setObjectName("formRow")
        tools_lay = QHBoxLayout(tools)
        tools_lay.setContentsMargins(0, 0, 0, 0)
        tools_lay.setSpacing(10)
        self.btn_scan_cookies = QPushButton("从浏览器读取")
        self.btn_scan_cookies.clicked.connect(self.scan_cookies)
        self.cookie_note = QLabel("只读本机浏览器里这几个站点的 Cookie")
        self.cookie_note.setObjectName("hintLabel")
        self.cookie_note.setWordWrap(True)
        tools_lay.addWidget(self.btn_scan_cookies)
        tools_lay.addWidget(self.cookie_note, 1)
        self.add_wide(lay, tools,
                      "读 Chrome / Edge / Brave / Vivaldi / Firefox 的 Cookie 库：**只读**、\n"
                      "只挑这几个站点的域名，找到就写进 feed_auth.json。\n"
                      "浏览器开着时那个库被它独占，读不了——会照实说；也可以先关掉浏览器再点。")

        lay = self.new_card(col, "显示")
        self.feed_lowkey_check = QCheckBox("低调显示")
        self.feed_lowkey_check.setChecked(bool(self.config.get("feed_lowkey", False)))
        self.add_wide(lay, self.feed_lowkey_check,
                      "工位上比老板键更不显眼的一道保险：只剩文字，字号配色和书页一致。")

        col.addStretch(1)

    # --- 登录（Cookie）：自动找 / 手动贴 ---------------------------------
    def _auth_data(self):
        try:
            import feed_sources as fs
            return fs.load_auth(fs.auth_path())
        except Exception:
            return {}

    def _refresh_auth_row(self, key):
        lab = getattr(self, "auth_rows", {}).get(key)
        if lab is None:
            return
        text = self.cookie_edits.get(key)
        if text is None:
            text = str((self._auth_data().get(key) or {}).get("cookie") or "")
        lab.setText("已配置" if str(text).strip() else "未配置")

    def edit_cookie(self, key, label):
        """手动贴一条 Cookie —— 浏览器锁着、或者它新版加密读不出来时的退路。"""
        cur = str((self._auth_data().get(key) or {}).get("cookie") or "")
        text, ok = QInputDialog.getText(self, "登录 %s" % label,
                                        "整行 Cookie（a=1; b=2，留空 = 清掉）：",
                                        QLineEdit.Normal, cur)
        if not ok:
            return
        self.cookie_edits[key] = text.strip()
        self._refresh_auth_row(key)

    def scan_cookies(self):
        """[从浏览器读取]：找一遍 → **只记下来**，点保存才落盘（取消就是没动过）。"""
        try:
            import feed_cookies
        except Exception as exc:
            QMessageBox.warning(self, "读不了浏览器", "这个模块没加载起来：%s" % exc)
            return
        found, notes = feed_cookies.scan()
        if not found:
            locked = list(dict.fromkeys(feed_cookies.locked_browsers()))
            if locked:
                names = "、".join(locked)
                answer = QMessageBox.question(
                    self, "要从浏览器读 Cookie",
                    "%s 正在运行，Cookie 库被它独占着，读不了。\n\n"
                    "现在关掉 %s 再读一次？（它下次打开会恢复标签页）" % (names, names),
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if answer == QMessageBox.Yes:
                    for name in locked:
                        feed_cookies.close_browser(name)
                    for _i in range(15):            # 等它真的退出（最多 3 秒）
                        if not feed_cookies.locked_browsers():
                            break
                        time.sleep(0.2)
                    found, notes = feed_cookies.scan()
        if not found:
            QMessageBox.information(
                self, "没找到 Cookie",
                "没能从浏览器里读到可用的 Cookie。\n\n"
                + "\n".join(notes[:4] or ["这台机器上没找到浏览器 profile"])
                + "\n\n可以点某一行的「粘贴」，直接把浏览器里的 Cookie 贴进来。")
            self.cookie_note.setText(feed_cookies.describe(found, notes))
            return
        for key, info in found.items():
            self.cookie_edits[key] = info["cookie"]
            self._refresh_auth_row(key)
        self.cookie_note.setText(feed_cookies.describe(found, notes) + "（点保存生效）")
        log_event("登录：从浏览器读到 %s" % "、".join(sorted(found)))

    def save_cookie_edits(self):
        """把这一轮贴/找到的 Cookie 合进 feed_auth.json（其它键原样保留）。"""
        edits = dict(getattr(self, "cookie_edits", {}) or {})
        if not edits:
            return
        try:
            import feed_sources as fs
            path = fs.auth_path()
            data = fs.load_auth(path)
            for key, text in edits.items():
                text = str(text or "").strip()
                if text:
                    ent = data.get(key) if isinstance(data.get(key), dict) else {}
                    ent["cookie"] = text
                    data[key] = ent
                elif isinstance(data.get(key), dict):
                    data[key].pop("cookie", None)
                    if not data[key]:
                        data.pop(key, None)
            fs.save_auth(path, data)
            log_event("登录：写回 feed_auth.json（%d 个来源）" % len(edits))
            # 刚贴/刚清的 Cookie：换掉已建好的来源对象里的登录态，并立刻排一轮同步
            # （换台机器也能用上，不用等 15 分钟那一轮）。主窗口是外面给的，拿不到就算了。
            win = getattr(self, "main_window", None)
            for name, arg in (("refresh_feed_auth", None), ("sync_kick", "cookies")):
                fn = getattr(win, name, None)
                if not callable(fn):
                    continue
                try:
                    fn() if arg is None else fn(arg)
                except Exception as exc:
                    log_event("登录：%s 没成（%s）" % (name, exc))
        except Exception as exc:
            log_event("写 feed_auth.json 失败: %s" % exc)

    def build_page_ui(self):
        col = self.new_page("界面")

        lay = self.new_card(col, "元素")
        self.check_corners = QCheckBox("显示角标")
        self.check_corners.setChecked(bool(self.config.get("show_corners", True)))
        self.add_wide(lay, self.check_corners,
                      "自动挡时窗口左上、右下那两条短角线（用来和背景区分边界）。\n"
                      "关掉就是彻底干净的一页。")

        self.check_bar = QCheckBox("显示底部信息栏")
        self.check_bar.setChecked(bool(self.config.get("show_bar", True)))
        self.add_wide(lay, self.check_bar,
                      "窗口底部那一条状态行：卡片页是剩余数量和评分后果，社区页是当前第几条。\n"
                      "关掉之后页面只剩正文。")

        col.addStretch(1)

    def build_page_privacy(self):
        col = self.new_page("隐私")

        lay = self.new_card(col, "防护")
        self.check_antishot = QCheckBox("系统级防截屏")
        self.check_antishot.setChecked(self.config.get("antishot_mode", False))
        self.check_antishot.toggled.connect(self.on_antishot_toggled)
        self.add_wide(lay, self.check_antishot,
                      "开启后，肉眼可见，但截图/录屏时窗口会完全消失（透明）。\n"
                      "使用 Windows 系统底层保护。")

        lay = self.new_card(col, "安全文档")
        safe_row = QWidget()
        safe_row.setObjectName("formRow")
        safe_layout = QHBoxLayout(safe_row)
        safe_layout.setContentsMargins(0, 0, 0, 0)
        safe_layout.setSpacing(8)
        self.safe_doc_input = QLineEdit(self.config.get("safe_doc_path", ""))
        self.safe_doc_input.setPlaceholderText("留空 = 用内置的工作周报体例")
        btn_pick_safe = QPushButton("选择…")
        btn_pick_safe.clicked.connect(self.pick_safe_doc)
        safe_layout.addWidget(self.safe_doc_input, 1)
        safe_layout.addWidget(btn_pick_safe)
        self.add_row(lay, "文件", safe_row,
                     "可选：指定本机的一份文档（TXT / MD / EPUB）。\n"
                     "读不出来会自动回落内置版——任何情况下都不会露出书页。")

        col.addStretch(1)

    def on_auto_mode_toggled(self, checked):
        self.btn_bg_color.setEnabled(not checked)
        self.btn_text_color.setEnabled(not checked)
        self.opacity_slider.setEnabled(True)
        self.check_solid_bg.setEnabled(bool(checked))

    def on_solid_bg_toggled(self, checked):
        """实色档是拖动即预览：勾上当场就不透明，不用等「保存并应用」。"""
        self.config["auto_bg_solid"] = bool(checked)
        if self.main_window:
            self.main_window.apply_style()
            self.main_window.save_config()

    def on_antishot_toggled(self, checked):
        if self.main_window:
            hwnd = int(self.main_window.winId())
            set_window_protection(hwnd, checked)

    def on_opacity_change(self, value):
        new_opacity = value / 100.0
        self.config["opacity"] = new_opacity
        if self.main_window:
            self.main_window.apply_style()

    def on_font_change(self, _value=None):
        """字号 / 字体也是拖动即预览：以前只在「保存并应用」时才读，而那时又不重排，
        结果就是"改了字号没反应，翻一页才变"。现在和行距/页边距一样即时生效并落盘。"""
        self.config["font_size"] = self.font_spin.value()
        self.config["font_family"] = self.font_combo.currentFont().family()
        self.config["font_weight"] = self.weight_combo.currentData()
        if self.main_window:
            self.main_window.apply_style()
            self.main_window.save_config()

    def on_typography_change(self, _value=None):
        """行距/段间距/页边距/首行缩进都是拖动即预览，并且**立刻写盘**。

        以前只改内存不落盘：改完不点「保存并应用」，一次崩溃/被杀/重启（比如我这边
        为了上新版重启一次）就会悄悄退回文件里旧的那个值——表现出来就是
        「页边距调整不生效」：调的时候看着对，下次打开又变回去了。"""
        self.config["line_spacing"] = self.spacing_spin.value()
        self.config["paragraph_spacing"] = self.para_spin.value()
        self.config["page_margin_chars"] = self.margin_spin.value()
        self.config["arrow_scroll_lines"] = self.arrow_spin.value()
        self.config["first_line_indent"] = self.indent_spin.value()
        self.config["paragraph_indent"] = self.para_indent_check.isChecked()
        if self.main_window:
            self.main_window.apply_style()
            self.main_window.save_config()

    def on_feed_scheme_change(self, _index=None):
        """社区页排版方案：灵犀 / DSH Desktop / 经典。写进 config，当场重排。

        正文块的字号、行高、段间距、标题阶梯、代码字号都跟着方案走（见 feed._scale）。
        """
        try:
            key = str(self.feed_scheme_combo.currentData() or feed_mod.FEED_SCHEME_DEFAULT)
        except Exception:
            key = "lingxi"
        self.config["feed_type_scheme"] = key
        if self.main_window:
            self.main_window.apply_style()      # 社区页正开着的话就地换排版
            self.main_window.save_config()

    def on_feed_font_change(self, _value=None):
        """社区页字体：勾上就写两个键，取消勾选就把键删掉（回到"跟着书页走"）。"""
        on = self.feed_font_check.isChecked()
        if on:
            self.config["feed_font_size"] = self.feed_font_spin.value()
            self.config["feed_font_family"] = self.feed_font_combo.currentFont().family()
        else:
            self.config.pop("feed_font_size", None)
            self.config.pop("feed_font_family", None)
        self.feed_font_row.setEnabled(on)
        if self.main_window:
            self.main_window.apply_style()      # 社区页正开着的话就地换字体
            self.main_window.save_config()

    def pick_text_color(self):
        color = QColorDialog.getColor()
        if color.isValid():
            self.temp_text_color = f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alpha()})"
            self.btn_text_color.setStyleSheet(f"background-color: {self.temp_text_color};")

    def pick_bg_color(self):
        color = QColorDialog.getColor(options=QColorDialog.ShowAlphaChannel)
        if color.isValid():
            self.temp_bg_color = f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alpha()})"
            self.btn_bg_color.setStyleSheet(f"background-color: {self.temp_bg_color};")

    def pick_anki_deck(self):
        """从正在运行的 Anki 里列出牌组（带今日待复习张数）供选择。

        Anki 没开 / 没装 AnkiConnect 时**照实说**，不静默给个空列表——
        否则人会以为"我没有牌组"，而其实是插件没连上。
        """
        if not self.main_window:
            return
        try:
            client = self.main_window.anki_client()
            client.ping()
            names = list(client.deck_names() or [])
            stats = client.deck_stats(names)
        except Exception as e:
            QMessageBox.warning(self, "读不到牌组", f"{type(e).__name__}\n\n{INSTALL_HINT}")
            return
        if not names:
            QMessageBox.information(self, "没有牌组", "Anki 里一个牌组都没有。")
            return
        labels = []
        for name in names:
            info = stats.get(name)
            if info is None:
                # 个别牌组（本机是「系统默认」）Anki 就是不给计数，照实说，别写"待复习 0"
                labels.append(f"{name}　（计数不可用）")
                continue
            due = int(info.get("new", 0)) + int(info.get("learn", 0)) + int(info.get("review", 0))
            labels.append(f"{name}　（待复习 {due}）")
        current = self.anki_deck_input.text().strip()
        index = names.index(current) if current in names else 0
        choice, ok = QInputDialog.getItem(self, "选择牌组", "隐形背诵用哪个牌组：",
                                          labels, index, False)
        if ok and choice:
            self.anki_deck_input.setText(names[labels.index(choice)])

    def test_anki_connection(self):
        """只在人主动点的时候连一次 Anki（打开设置不该被 Anki 拖住）。"""
        if not self.main_window:
            return
        try:
            client = self.main_window.anki_client()
            version = client.ping()
            cards = client.reviewed_today()
        except Exception as e:
            QMessageBox.warning(self, "连不上 AnkiConnect", f"{type(e).__name__}\n\n{INSTALL_HINT}")
            return
        QMessageBox.information(self, "连上了",
                               f"AnkiConnect 版本 {version}\n今日已复习 {cards} 张")

    def pick_safe_doc(self):
        """挑一份本机文档当"安全文档"（有人看屏幕时顶上）。"""
        options = QFileDialog.Options() | QFileDialog.DontUseNativeDialog
        path, _ = QFileDialog.getOpenFileName(
            self, "选择安全文档", "",
            "文档 (*.txt *.md *.epub);;纯文本 (*.txt *.md);;EPUB (*.epub);;All Files (*)",
            options=options)
        if path:
            self.safe_doc_input.setText(path)

    def accept(self):
        self.config["font_size"] = self.font_spin.value()
        self.config["font_family"] = self.font_combo.currentFont().family()
        self.config["font_weight"] = self.weight_combo.currentData()
        self.config["line_spacing"] = self.spacing_spin.value()
        self.config["paragraph_spacing"] = self.para_spin.value()
        self.config["page_margin_chars"] = self.margin_spin.value()
        self.config["arrow_scroll_lines"] = self.arrow_spin.value()
        self.config["first_line_indent"] = self.indent_spin.value()
        self.config["paragraph_indent"] = self.para_indent_check.isChecked()
        if self.feed_font_check.isChecked():
            self.config["feed_font_size"] = self.feed_font_spin.value()
            self.config["feed_font_family"] = self.feed_font_combo.currentFont().family()
        else:
            self.config.pop("feed_font_size", None)
            self.config.pop("feed_font_family", None)
        self.config["boss_key"] = self.boss_key_input.text().strip()
        self.config["peek_key"] = self.peek_key_input.text().strip()
        self.config["safe_key"] = self.safe_key_input.text().strip()
        self.config["safe_doc_path"] = self.safe_doc_input.text().strip()
        self.config["anki_key"] = self.anki_key_input.text().strip() or "ctrl+alt+a"
        self.config["feed_key"] = self.feed_key_input.text().strip() or "ctrl+alt+f"
        self.config["lowkey_key"] = self.lowkey_key_input.text().strip() or "e"
        self.config["solid_key"] = self.solid_key_input.text().strip() or "ctrl+alt+b"
        lowkey_now = self.feed_lowkey_check.isChecked()
        _win = self.main_window
        if _win is not None:
            if lowkey_now != bool(self.config.get("feed_lowkey", False)):
                # 图要不要落地变了，手里那份得重取（缓存里存的是"要不要图"的答案）
                _win._feed_memo.clear()
            for _src in (getattr(_win, "feed_sources", None) or []):
                try:
                    _src.images_off = lowkey_now   # 当场生效，不用重启
                except Exception:
                    pass
        self.config["feed_lowkey"] = lowkey_now
        self.config["anki_deck"] = self.anki_deck_input.text().strip()
        self.config["anki_swallow_keys"] = self.anki_swallow_check.isChecked()
        self.config["anki_conceal"] = self.anki_conceal_check.isChecked()
        self.config["anki_api_key"] = self.anki_api_key_input.text().strip()
        self.config["text_color"] = self.temp_text_color
        self.config["bg_color"] = self.temp_bg_color
        self.config["ghost_mode"] = self.check_ghost_mode.isChecked()
        self.config["auto_mode"] = self.check_auto_mode.isChecked()
        self.config["auto_bg_solid"] = self.check_solid_bg.isChecked()
        self.config["antishot_mode"] = self.check_antishot.isChecked()
        self.config["show_corners"] = self.check_corners.isChecked()
        self.config["show_bar"] = self.check_bar.isChecked()
        if self.source_checks:
            # 只留勾上的键。一个都没勾就是空列表 = 全关（只剩离线示例那一页）
            self.config["feed_sources"] = [k for k, cb in self.source_checks.items()
                                           if cb.isChecked()]
        self.save_cookie_edits()
        if self.main_window:
            # 「保存并应用」= 真的生效、真的落盘（字体这类只在保存时才改的项也在里面）
            self.main_window.apply_style()
            self.main_window.save_config()
        super().accept()

    def reject(self):
        self.config["opacity"] = self.original_opacity
        # 排版的实时预览要退回去：点取消就该保持原样，不能偷偷留下预览值
        for key, value in self.original_typography.items():
            if value is None:
                self.config.pop(key, None)
            else:
                self.config[key] = value
        if self.main_window:
            self.main_window.apply_style()
            self.main_window.save_config()
            set_window_protection(int(self.main_window.winId()), self.config.get("antishot_mode", False))
        super().reject()


# ================= 主程序 =================
class FeedSearchEdit(QLineEdit):
    """社区搜索条：Esc 收起，点到别处也收起（点正文就当放弃这一搜）。

    为什么不用模态对话框（`QInputDialog`）：按 f 之后整个窗口被对话框压着，人看不见上一页
    是什么样；这条是**浮在正文顶上的一条**，回车之前原列表一直在下面，随时能反悔。
    """

    def __init__(self, parent=None, on_hide=None):
        QLineEdit.__init__(self, parent)
        self._on_hide = on_hide

    def _close(self):
        """收起，并且把焦点**还回去**。

        Qt 里 hide() 一个正拿着焦点的子控件，焦点就悬空了；悬空之后窗口收不到
        keyPressEvent，`c`/`d`/`Esc` 一起失灵——真人 2026-11-02 搜完就是这个：
        "搜索完怎么没别的交互了，我没法cd也没法esc"。"""
        self.hide()
        self.clearFocus()
        if self._on_hide is not None:
            try:
                self._on_hide()
            except Exception:
                pass

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self._close()
            return
        QLineEdit.keyPressEvent(self, event)

    def focusOutEvent(self, event):
        self.hide()
        QLineEdit.focusOutEvent(self, event)


class StealthReader(QWidget):
    update_text_signal = pyqtSignal(str, bool)
    # 四个模式键（老板键/偷瞄/安全文档/背诵）都走全局热键注册（keyboard 库），窗口不在前台
    # 也能按；库的回调跑在它自己的分发线程上，所以一律发信号回主线程做事。
    hotkey_signal = pyqtSignal()
    peek_hotkey_signal = pyqtSignal()
    safe_hotkey_signal = pyqtSignal()
    review_hotkey_signal = pyqtSignal()
    feed_hotkey_signal = pyqtSignal()
    lowkey_hotkey_signal = pyqtSignal()          # 无图开关（钩子线程 → 主线程）
    solid_hotkey_signal = pyqtSignal()           # 融景「背景用实色」开关（同上）
    # 社区页取数一律在后台线程里跑，取回来用这个信号回主线程（payload 一律是普通 Python 对象）
    feed_data_signal = pyqtSignal(str, object)
    # 偷瞄模式的钩子回调只发信号（QueuedConnection），翻页和退出都回到主线程做
    peek_wheel_signal = pyqtSignal(int)
    peek_exit_signal = pyqtSignal(str)
    # 偷瞄里在窗口上按右键：带上屏幕坐标回主线程弹菜单
    peek_menu_signal = pyqtSignal(int, int)
    # 背诵模式的按键也来自钩子线程（那里不能碰界面），一律发信号回主线程处理
    review_key_signal = pyqtSignal(str)
    # 社区页的键也来自钩子线程（偷瞄时窗口不聚焦，只能在全局层收），发回主线程处理
    feed_key_signal = pyqtSignal(int)
    # 书页的翻页/滚动键同理：偷瞄里按空格、方向键不该被当成"别的输入"而退出偷瞄
    book_key_signal = pyqtSignal(str)
    # 偷瞄里按 Esc 且统计/目录面板开着：只收面板、不退偷瞄（同"菜单开着 Esc 只关菜单"）
    peek_panel_close_signal = pyqtSignal()
    # 书架后台算完字数（epub 要解压，不能在界面线程读），发回主线程
    shelf_totals_signal = pyqtSignal(dict)
    # 同步线程合并完，把"本地形状的数据"发回主线程写回（绝不从后台线程碰 self.config）
    sync_applied_signal = pyqtSignal(object)
    # 同步状态变化（成功/失败/待同步），给界面上的状态行用
    sync_status_signal = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.load_config()
        self.is_settings_open = False

        # --- 本地书籍数据 ---
        self.is_local_mode = False  # 模式标记
        self.local_full_text = ""  # 本地文件全文内容
        self.local_start_index = 0  # 当前页起始字符在全文中的索引 (锚点)
        self.local_page_history = []  # 记录翻页历史，用于"上一页"
        self.local_file_path = ""  # 当前文件路径
        self.local_chapters = []  # 本地书目录 [(标题, 起始偏移, 层级)]；epub 和 txt 都会有
        self.local_heading_offsets = set()  # 标题行的字符偏移，首行缩进要跳过它们
        self.book_links = {}  # {字符偏移: 对面那一处偏移}：注释标记点一下就能互跳
        self.displaying_local_text = False  # 当前显示的文本是否来自本地书（防止标题表串到网络章节上）

        # --- 划线 / 书签 ---
        self.annotations = load_annotations()   # {书key: {"highlights": [...], "bookmarks": [...]}}
        self.highlight_default_color = "yellow"  # 上次用过的颜色即下次默认

        # --- 阅读统计（口径全在 reading_stats.py 顶部）---
        self.stats_data = reading_stats.load(stats_path())
        self.stats_session = None      # 正在记的这一场：{key,title,start,sec,chars,pos}
        self.stats_active_ts = 0.0     # 最近一次"人在读"的信号（monotonic）
        self.stats_timer = QTimer(self)
        self.stats_timer.setInterval(reading_stats.TICK_SEC * 1000)
        self.stats_timer.timeout.connect(self._stats_tick)
        self.stats_timer.start()

        # --- 云端同步（细节全在 sync_engine.py；这里只有接线）---
        self._sync_worker = None        # 后台线程，第一次要同步时才起
        self._sync_timer = QTimer(self)  # 防抖：改完等一会儿再同步
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self._sync_fire)
        self._sync_pull = QTimer(self)   # 周期闹钟：没改动也每 5 分钟问一次远端
        self._sync_pull.setInterval(SYNC_PULL_EVERY_SEC * 1000)
        self._sync_pull.timeout.connect(self._sync_periodic)
        self._sync_ready = False        # 起来这一路存盘不算"改动"，别触发同步
        self._sync_applying = False     # 正在把远端结果写回，期间的 save_config 不再触发同步
        self._sync_last_fire = 0.0      # 上一轮真跑的时间（限速用）
        self._sync_last_status = {}     # 给界面看的最后一次结果
        self.sync_applied_signal.connect(self._on_sync_applied)
        self.sync_status_signal.connect(self._on_sync_status)
        QTimer.singleShot(8000, self._sync_boot)     # 起来 8 秒后跑第一次（别跟首屏抢）
        self.is_popup_open = False               # 弹菜单/对话框时别让幽灵模式把字淡掉
        self.ghost_veiled = False                # 幽灵态下连高亮一起藏，别让彩色条露馅
        self.filter_drag_origin = None           # 中键/Alt+左键拖动窗口用
        self.action_panel = None                 # 划线确认面板（同一时刻只有一个）
        self.pending_selection = None            # 待确认的划选 (start, end, text)

        # --- 偷瞄模式（Ctrl+E 浮现 + 全局滚轮翻页）---
        self.peek_mode = False
        self.peek_was_visible = False   # 进入偷瞄前窗口是否可见，退出时照原样恢复
        self.peek_window_rect = None    # 窗口在屏幕上的物理像素矩形（钩子线程只读这个）
        self.peek_menu_open = False     # 偷瞄里弹出的右键菜单开着：这时按键不退出偷瞄
        self.peek_panel = None          # 偷瞄里浮着的统计/目录面板（同一时刻最多一个）
        self.peek_panel_open = False    # 面板开着：Esc 只收面板、不退偷瞄
        self.peek_wheel_captured = True # 偷瞄里滚轮归我们；按 q 暂放给系统，再按 q 收回来
        self.stats_dialog = None        # 阅读统计窗口（e / 右键菜单共用）
        self.marks_dialog = None        # 目录/书签/划线窗口（非模态路径；Ctrl+L 仍走模态）
        self.peek_last_toggle = 0.0     # 和老板键一样防连击
        self.peek_last_exit = 0.0       # 刚退出的一瞬，Ctrl+E 的余波不再当新指令
        self.peek_shortcut = None
        self.peek_input_hook = GlobalInputHook(self)

        # --- 安全文档模式（有人看屏幕时换成一份预置的工作文档）---
        self.safe_mode = False
        self.safe_snapshot = None       # 进模式前的书状态，退出时按它恢复
        self.safe_shortcut = None
        self.review_shortcut = None

        # --- 隐形背诵模式（Anki 卡片当文档看）---
        self.review_mode = False
        self.review_session = None      # 牌组 / 当前卡 / 是否翻面 / 本次已背 / 上次提示
        self.review_snapshot = None     # 进背诵前的书状态（和安全文档共用同一套快照函数）
        self.review_client = None       # anki_client.AnkiClient，惰性创建
        self.review_busy_until = 0.0    # Anki 忙时的退避到什么时候
        self.review_entering = False    # 正在后台打开牌组（这期间再按热键不重复进）
        self.review_media_dir = ""      # collection.media：进牌组时取一次就缓存（每次取要 60ms）
        self.review_poll_tick = 0       # 对账节拍：计数不用每拍都拉
        # AnkiConnect 一律在这个后台线程里跑（每个 gui* 调用固定 ~60ms，不能放主线程）
        self.anki_worker = None
        self.anki_tasks = {}            # task_id -> {ok, err, key}
        self.anki_inflight = set()      # 排队/执行中的任务 key（去重：对账不许堆队）
        self.anki_task_seq = 0

        # --- 社区统一流（知乎/V2EX/微博…统一成一种帖子，当第三个内容页）---
        self.feed_mode = False
        self.feed_snapshot = None       # 进社区页前的书状态（和安全文档/背诵共用同一套快照函数）
        self.feed_shortcut = None
        self.lowkey_shortcut = None
        self.solid_shortcut = None
        self.feed_nav = None            # feed.FeedNav：选中/翻页/进详情/折叠全在它里面
        self.feed_sources = []          # 已登记的来源适配器（批次 B 起每加一个站就在这里多一个）
        self.feed_source_i = 0
        self.feed_busy = False          # 后台取数中（同一次取数不重复发）
        self._feed_children_busy = False  # 子评论正在取（"还有 N 条回复"点开后）
        self.feed_more_armed = True     # 到底自动续页：一次到底只触发一次
        self.feed_pending = None        # 忙着的时候来的取数请求，等回来补上（见 feed_load）
        self.feed_board_pending = False  # 正在拉板块表（回来要弹选择器，见 feed_load_boards）
        self.feed_boards_tried = set()   # 拉过全量板块表的来源（拉不到也别反复去拉）
        self.feed_detail_top = False     # 刚点进帖子：正文回来时把视图钉在顶部
        self.feed_switch_prev = None     # 上次切社区/切板块之前的样子（Z 撤回用）
        self.feed_search_text = ""       # 正在搜什么（空 = 不在搜索）；f 输入、回车确认
        self.feed_search_box = None      # 搜索条（第一次按 f 才建）
        self.feed_list_pos = {}          # (来源, 板块) -> 列表滚到哪了（本次会话内有效）
        self.feed_restore_pos = None     # 下一次重画之后要落到的位置（None = 保持原样）
        self._feed_pending_scroll = None  # 已经排上队、还没执行的那次恢复（可以被取消）
        self._feed_press_had_sel = False  # 按下那一刻是不是正选着字（选字就别折叠/别进帖）
        self.feed_gen = 0               # "视图代次"：换代后回来的旧结果一律丢掉（见 on_feed_data）
        # 内存里留一份刚取到的内容：切栏目/退回列表/再进同一个帖子时**先把它画上去**，
        # 后台照旧去取（磁盘缓存 TTL 一到就得重新请求，小红书那一页要 1.7 秒），
        # 取回来的内容如果一模一样就不再重排——这条同时治好了"刷新一下整页抖一下、滚动条归位"。
        self._feed_memo = {}
        self._feed_sig = None           # 上次真正画出来的内容签名（见 _feed_sig_now）
        self._feed_inflight = {}        # 正在取的 key -> Event：后来的等前面那个，不重复发请求
        self.FEED_MEMO_TTL = 90         # 内存里这份多久算"还热"（秒）：热就不发请求，"刷新"照样真取
        self._feed_warm_post = None     # 光标底下那条（停稳了就去预取它）
        self._feed_warm_timer = QTimer(self)
        self._feed_warm_timer.setSingleShot(True)
        self._feed_warm_timer.setInterval(150)
        self._feed_warm_timer.timeout.connect(self._feed_warm_now)
        # 文字直播：详情页是一条"进行中"的比赛就每 20 秒静默再问一次（人不用一直按 R）。
        # 只在**详情页且比赛没结束**时开着：别让它在列表页或已结束的比赛上白跑请求。
        self.feed_live_timer = QTimer(self)
        self.feed_live_timer.setInterval(5000)      # 真人要的"每 5 秒刷一次"
        self.feed_live_timer.timeout.connect(self.feed_live_tick)
        # 5 秒一拍这么密，失败必须自己退让（见 feed_live_tick / on_feed_data）
        self._feed_live_fail = 0                     # 连着失败了几拍
        self._feed_live_retry_at = 0.0               # 退让到什么时候之前不发请求
        self._feed_live_mode_was = ""                 # 上一帧在盯什么（""/detail/list）
        self._feed_live_best = {}                     # (来源, 比赛id) → (进度, 见过的摘要)
        if FEED_OK:
            _seen_before = self.config.get("feed_sources_seen")
            try:
                self.feed_sources = feed_mod.build_sources(
                    os.path.join(RES_DIR, "feed_demo"),
                    cache_root=os.path.join(APP_DIR, "cache", "feed"),
                    config=self.config, log=log_event)
            except Exception as _e:
                log_event(f"社区源登记失败: {_e}")
            # 启动时把新来源补进了配置（见 feed_sources._add_new_sources）：立刻落盘，
            # 不然人这次在设置里关掉它、下次启动又被补回来
            if self.config.get("feed_sources_seen") != _seen_before:
                try:
                    self.save_config()
                except Exception as _e:
                    log_event(f"补新来源后存配置失败: {_e}")
            self.feed_nav = feed_mod.FeedNav()
            # 上次停在哪个来源就回到哪个（配置里记的是 key；找不到就回默认的混流）
            want = str(self.config.get("feed_source") or "")
            if want:
                for _i, _s in enumerate(self.feed_sources):
                    if getattr(_s, "key", "") == want:
                        self.feed_source_i = _i
                        break

        # 老板键看门狗：keyboard 库的监听线程偶尔会静默死亡（锁屏/睡眠/钩子被系统强拆），
        # 每 45 秒查一次，死了就重新注册
        # 物理轮询兜底（见 poll_hotkeys）：低级钩子被系统悄悄摘掉后，重挂最多要等 90 秒，
        # 真人在这 90 秒里按老板键就是"叫不回来"。这条路查物理键位，跟钩子死活无关。
        self.hotkey_poll_state = {}
        self.hotkey_poll_keys = []
        self._hook_seen_at = 0.0
        self.hotkey_poll_timer = QTimer(self)
        self.hotkey_poll_timer.setInterval(180)
        self.hotkey_poll_timer.timeout.connect(self.poll_hotkeys)
        self.hotkey_poll_timer.start()
        # 窗口"Windows 说可见、人屏幕上却没有"的定时复核（见 guard_window_visible）
        self._place_cooldown_until = 0.0    # 摆完先安静 30 秒，别在屏幕上抽
        self._place_fail_streak = 0         # 连续摆不好就闭嘴（不然就是一闪一闪）
        self.screen_guard_timer = QTimer(self)
        self.screen_guard_timer.setInterval(5000)
        self.screen_guard_timer.timeout.connect(self.guard_window_visible)
        self.screen_guard_timer.start()
        self.hotkey_watchdog = QTimer(self)
        self.hotkey_watchdog.setInterval(45000)
        self.hotkey_watchdog.timeout.connect(self.check_hotkeys_alive)
        self.hotkey_watchdog.start()
        self.hotkey_reregister_tick = 0   # 看门狗每两拍静默重挂一次，理由见 check_hotkeys_alive

        # --- 界面控制 ---
        self.single_line_height = 20
        self.is_mouse_in = False
        self.is_resizing = False
        self.is_moving = False
        self.resize_margin = 15
        self._last_resize_repage = 0.0
        self.last_toggle_time = 0
        self.local_shortcut = None
        self.oldPos = QPoint(0, 0)

        self.chameleon_timer = QTimer(self)
        self.chameleon_timer.setInterval(500)
        self.chameleon_timer.timeout.connect(self.adjust_color_to_background)

        # 启动器叫醒：桌面快捷方式再点一次，第二个进程撞上单实例互斥体，就用这个事件
        # 让已经在跑的这个把窗口亮出来（400ms 一次，读一下自动复位的事件，代价可以忽略）。
        self._wake_event = create_wake_event()
        self._wake_timer = QTimer(self)
        self._wake_timer.setInterval(400)
        self._wake_timer.timeout.connect(self.poll_wake_event)
        if self._wake_event:
            self._wake_timer.start()

        # 视线滚到哪、进度就记到哪：滚轮会连续触发，攒一会儿再落盘
        self.progress_save_timer = QTimer(self)
        self.progress_save_timer.setSingleShot(True)
        self.progress_save_timer.setInterval(1200)
        self.progress_save_timer.timeout.connect(self.save_config)

        # 背诵时和 Anki 对账：人可能跑去 Anki 自己的窗口答题，窗口可见时每 2.5 秒核一次
        self.review_timer = QTimer(self)
        self.review_timer.setInterval(2500)
        self.review_timer.timeout.connect(self.review_tick)

        self.initUI()
        self.initTray()

        self.update_text_signal.connect(self.on_update_text_safe)
        # 热键"同一下只认第一次"的标记（见 hotkey_is_repeat）：tag -> 这一下按的键名，
        # 松键回调负责清。没有它，按住老板键不放会被系统自动重复连点成"显示-隐藏-显示"。
        self._hotkey_gate = {}
        self._hotkey_gate_at = {}
        self.hotkey_signal.connect(lambda: self.toggle_window("hotkey"))
        self.peek_hotkey_signal.connect(self.toggle_peek)
        self.safe_hotkey_signal.connect(self.toggle_safe_mode)
        self.review_hotkey_signal.connect(self.toggle_review_mode)
        self.feed_hotkey_signal.connect(self.toggle_feed_mode)
        self.lowkey_hotkey_signal.connect(self.toggle_lowkey)
        self.solid_hotkey_signal.connect(self.toggle_solid_bg)
        self.feed_data_signal.connect(self.on_feed_data, Qt.QueuedConnection)
        self.peek_wheel_signal.connect(self.on_peek_wheel, Qt.QueuedConnection)
        self.peek_exit_signal.connect(self.on_peek_exit, Qt.QueuedConnection)
        self.peek_menu_signal.connect(self.show_peek_menu, Qt.QueuedConnection)
        self.review_key_signal.connect(self.on_review_key, Qt.QueuedConnection)
        self.feed_key_signal.connect(self.on_feed_peek_key, Qt.QueuedConnection)
        self.book_key_signal.connect(self.on_peek_book_key, Qt.QueuedConnection)
        self.peek_panel_close_signal.connect(self.on_peek_panel_close, Qt.QueuedConnection)
        self.shelf_totals_signal.connect(self.on_shelf_totals, Qt.QueuedConnection)
        # 最后一道保险：任何退出路径（托盘退出、右键退出、关窗、异常退出）都要停掉 Anki
        # 后台线程。QThread 还在跑就被析构，PyQt 会直接崩，而且 Anki 可能停在"藏起来"的状态。
        try:
            QApplication.instance().aboutToQuit.connect(self.stop_anki_worker)
        except Exception:
            pass

        self.refresh_hotkeys()
        self.register_session_notification()   # 锁屏解锁后靠它主动重挂热键
        # 上次进程要是被强杀（任务管理器/崩溃），Anki 可能还停在我们藏起来的状态：延迟一会儿体检一次
        QTimer.singleShot(1500, self.recover_anki_window)

        # 尝试恢复上次打开的本地文件
        if self.config.get("last_local_file") and os.path.exists(self.config["last_local_file"]):
            self.update_text_signal.emit("正在恢复上次阅读...", False)
            QTimer.singleShot(500, self.restore_last_local_file)
        else:
            self.update_text_signal.emit("欢迎使用。\n右键菜单打开本地书籍或书架。", False)

        if self.config.get("antishot_mode", False):
            QTimer.singleShot(100, lambda: set_window_protection(int(self.winId()), True))

    def restore_last_local_file(self):
        path = self.config["last_local_file"]
        pos = self.config.get("last_local_pos", 0)
        self.load_local_file(path, target_pos=pos)

    # --- 打开本地文件 (防止 0xC0000409 崩溃) ---
    def open_local_file_dialog(self):
        if self.review_mode:
            # 要换书了：先把背诵退掉，免得卡片和书混在一起
            self.exit_review_mode(reason="open_book")
        options = QFileDialog.Options()
        # 【关键】禁用 Windows 原生对话框，改用 Qt 内置对话框
        options |= QFileDialog.DontUseNativeDialog

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择书籍文件",
            "",
            "书籍 (*.epub *.txt);;EPUB (*.epub);;纯文本 (*.txt);;All Files (*)",
            options=options
        )

        if file_path:
            # 按"这本书自己"记的位置续读：同一本接着读，换了书切回来也接着读
            self.open_local_path(file_path)

    def load_local_file(self, file_path, target_pos=0):
        try:
            content = ""
            chapters = []
            headings = set()
            links = {}
            if file_path.lower().endswith(".epub"):
                # epub：转成纯文本 + 章节目录 + 标题行（标题用来跳过首行缩进）+ 注释互跳表
                try:
                    content, chapters, headings, links = load_epub_with_headings(file_path)
                except zipfile.BadZipFile:
                    self.update_text_signal.emit("EPUB 打不开（文件损坏或不是 epub）", False)
                    return
                except Exception as e:
                    self.update_text_signal.emit(f"EPUB 解析失败: {e}", False)
                    return
                if not content:
                    self.update_text_signal.emit("EPUB 没有可读文字", False)
                    return
            else:
                # 尝试多种编码读取
                try:
                    with open(file_path, 'r', encoding='utf-8-sig') as f:
                        content = f.read()
                except UnicodeDecodeError:
                    try:
                        with open(file_path, 'r', encoding='gb18030') as f:
                            content = f.read()
                    except Exception as e:
                        self.update_text_signal.emit(f"编码无法识别，请转为UTF-8或GBK", False)
                        return
                # 纯文本没有结构信息，只能按字面规则猜标题行（顺便当成目录用）
                headings = detect_txt_headings(content)
                chapters = txt_chapters_from_headings(content, headings)

            if not content:
                self.update_text_signal.emit("文件为空", False)
                return

            self.is_local_mode = True
            self.local_file_path = file_path
            self.local_full_text = content
            self.note_book_opened(file_path, len(content))   # 书架：字数和「上次读」
            self.local_chapters = chapters
            self.local_heading_offsets = headings
            self.book_links = links          # TXT 没有链接，这里是空表

            # 安全校验索引
            safe_pos = min(max(0, target_pos), len(content) - 1)
            self.local_start_index = safe_pos
            self.local_page_history = []

            # 【关键】加载时立即保存配置
            self.config["last_local_file"] = file_path
            self.config["last_local_pos"] = safe_pos
            self.save_config()

            # 划线/书签的偏移按原文校正一次（书换了文件时靠它救回来）
            self.validate_annotations()

            self.render_local_page()

            if safe_pos > 0:
                # 不再往书页上打"已恢复进度"消息——那会覆盖正文，让下一次翻页的几何测量
                # 把消息长度当成页宽，每次恢复后都固定偏移同样多的字
                log_event(f"恢复阅读进度: {os.path.basename(file_path)} @ {safe_pos}")

        except Exception as e:
            traceback.print_exc()
            self.update_text_signal.emit(f"打开文件失败: {str(e)}", False)

    # --- 排版：行距 / 段间距 / 页边距（统一切口） ---
    def line_spacing_percent(self):
        return clamp_config_int(self.config, "line_spacing", LINE_SPACING_DEFAULT,
                                LINE_SPACING_MIN, LINE_SPACING_MAX)

    def paragraph_spacing_percent(self):
        return clamp_config_int(self.config, "paragraph_spacing", 0,
                                PARA_SPACING_MIN, PARA_SPACING_MAX)

    def paragraph_spacing_px(self):
        """段间距按行高换算：行高多少，就按百分比给多少空白。"""
        line_height = QFontMetrics(self.text_edit.font()).lineSpacing()
        return int(line_height * self.paragraph_spacing_percent() / 100)

    def char_width(self):
        """1 字 = 一个全角空格宽（换字号、换字体跟着变）。"""
        return QFontMetrics(self.text_edit.font()).horizontalAdvance("\u3000")

    def page_margin_chars(self):
        """页边距，单位"字"：四边同一个值，字号/字体一变就跟着等比变，不会越看越细。

        老配置里 page_margin 存的是像素（载入时 load_config 会留个换算标记），
        这里拿到当前字体后换算一次并固化，之后就只认 page_margin_chars 了。"""
        legacy_px = self.config.pop("_page_margin_legacy_px", None)
        if legacy_px is not None:
            try:
                px = float(legacy_px)
            except (TypeError, ValueError):
                px = 0.0
            self.config["page_margin_chars"] = round(max(0.0, px) / max(1, self.char_width()), 2)
            self.config.pop("page_margin", None)
        return clamp_config_number(self.config, "page_margin_chars", PAGE_MARGIN_DEFAULT,
                                   PAGE_MARGIN_MIN, PAGE_MARGIN_MAX)

    def book_font_px(self):
        """阅读字号，单位**像素**（1 = 1 逻辑像素，和社区页 `feed_font_size` 同一套）。"""
        try:
            size = int(self.config.get("font_size") or 0)
        except (TypeError, ValueError):
            size = 0
        if not BOOK_FONT_PX_MIN <= size <= BOOK_FONT_PX_MAX:
            size = BOOK_FONT_PX_DEFAULT
        return size

    def _pt_for_px(self, px):
        """`QTextCharFormat` 只认磅（`setFontPointSize`），这儿按控件当前逻辑 DPI 折一次。

        折回去还是"这么多像素"：pt = px × 72 / 逻辑 DPI，所以 200% 屏上也不会大小不一。
        """
        try:
            dpi = float(self.text_edit.logicalDpiY() or 0)
        except Exception:
            dpi = 0.0
        if dpi <= 0:
            dpi = 96.0
        return max(1.0, float(px) * 72.0 / dpi)

    def _book_font(self):
        """阅读页该用的字体：**只看配置**，不看控件此刻是什么（那可能刚被别的页换过）。"""
        font = QFont(resolve_font_family(self.config.get("font_family", "Microsoft YaHei")))
        font.setPixelSize(self.book_font_px())
        font.setWeight(clamp_config_int(self.config, "font_weight", QFont.Normal, 0, 99))
        return font

    def _pin_book_font(self, tag=""):
        """把书页字体按阅读设置钉死：控件字体、文档默认字体、**每个字符的 charFormat**。

        三层里最狠的是第三层：字符自己带的字体优先级最高，只钉前两层的话屏幕上照样是
        上一页那套字。真人报过"进社区页点个帖子、退出之后阅读字体变成帖子那个"，
        而 `document().defaultFont()` 这时读出来是对的——所以以前那些只查默认字体的
        断言全绿，人也确实看见了不一样的字体。
        只在**真的钉回来过**（原本某一层和配置不符）时才记一行日志，平时不刷屏。
        """
        font = self._book_font()
        doc = self.text_edit.document()
        want = (font.family(), int(font.pixelSize()))
        had_ctrl = (self.text_edit.font().family(), int(self.text_edit.font().pixelSize()))
        had_doc = (doc.defaultFont().family(), int(doc.defaultFont().pixelSize()))
        self.text_edit.setFont(font)
        doc.setDefaultFont(QFont(font))
        cur = QTextCursor(doc)
        cur.select(QTextCursor.Document)
        fmt = QTextCharFormat()
        fmt.setFontFamily(font.family())
        fmt.setFontPointSize(self._pt_for_px(self.book_font_px()))
        fmt.setFontWeight(font.weight())
        cur.mergeCharFormat(fmt)          # 合并：只改字体，别的字符属性（划线颜色之类）不动
        self.text_edit.moveCursor(QTextCursor.Start)
        if tag and (had_ctrl != want or had_doc != want):
            log_event("书页字体被带跑过，已按阅读设置钉回来（%s：控件 %s/%spx、文档 %s/%spx → %s/%spx）"
                      % (tag, had_ctrl[0], had_ctrl[1], had_doc[0], had_doc[1],
                         want[0], want[1]))

    def page_margin_px(self):
        return int(round(self.char_width() * self.page_margin_chars()))

    def first_line_indent_chars(self):
        return clamp_config_number(self.config, "first_line_indent", FIRST_LINE_INDENT_DEFAULT,
                                   FIRST_LINE_INDENT_MIN, FIRST_LINE_INDENT_MAX)

    def paragraph_indent(self):
        """界面上那个「段落缩进」开关。"""
        return bool(self.config.get("paragraph_indent", True))

    def heading_no_indent(self):
        """标题不缩进是自动行为；这个键只留给 txt 猜错标题时手动关掉。"""
        return bool(self.config.get("heading_no_indent", True))

    def first_line_indent_px(self):
        """1 字符 = 一个全角空格的宽度，换字号字体时会跟着变。"""
        if not self.paragraph_indent() or self.first_line_indent_chars() <= 0:
            return 0
        return int(round(self.char_width() * self.first_line_indent_chars()))

    def skip_first_line_indent(self):
        """挑出不该缩进的块：标题行，以及页首落在段落中间时的续行。

        正文是一整串纯文本，所以"这段是不是标题"只能靠字符偏移查表；
        "这块是不是段落开头"则看它前一个字符是不是换行——翻页是按像素切的，
        一页的第一块经常是上一段的后半截，给它加缩进会像是新起了一段。"""
        if self.first_line_indent_px() <= 0:
            return
        local = self.displaying_local_text
        start = self.local_start_index if local else 0
        source = self.local_full_text if local else None
        headings = self.local_heading_offsets if (local and self.heading_no_indent()) else set()

        no_indent = QTextBlockFormat()
        no_indent.setTextIndent(0)
        block = self.text_edit.document().begin()
        while block.isValid():
            absolute = start + block.position()
            if absolute in headings:
                QTextCursor(block).mergeBlockFormat(no_indent)
            elif source is not None and absolute > 0 and source[absolute - 1:absolute] != "\n":
                QTextCursor(block).mergeBlockFormat(no_indent)
            block = block.next()

    def apply_text_format(self):
        """行距/段间距/页边距/首行缩进：Qt 样式表里没有这些属性，只能写进文本格式和文档本身。
        每次换文本都要重新套一遍，否则翻页探测会按上一套排版测量。"""
        document = self.text_edit.document()

        margin = self.page_margin_px()
        # 页边距一律用视口留白（viewportMargins）：文档留白会跟着内容滚走，
        # 偷瞄/滚轮一滚顶部就没边距了；视口留白是固定的框，滚动也吃不掉。
        if document.documentMargin() != 0:
            document.setDocumentMargin(0)

        block_format = QTextBlockFormat()
        block_format.setLineHeight(self.line_spacing_percent(), QTextBlockFormat.ProportionalHeight)
        block_format.setTopMargin(self.paragraph_spacing_px())
        block_format.setTextIndent(self.first_line_indent_px())
        # 两端对齐：中文排版本来就该这样。右边缘从"参差"变成一条线，顺带把"放不下一个整字"
        # 剩下的那几像素（视口宽 mod 字宽）摊进字间，右留白才和左留白对称。
        # 段末短行不受影响（Qt 不拉伸段落的最后一行），标题是单行块，同样不会被拉伸。
        block_format.setAlignment(Qt.AlignJustify)

        cursor = QTextCursor(document)
        cursor.select(QTextCursor.Document)
        cursor.mergeBlockFormat(block_format)

        # 第一段不留上边距，否则每页顶部会凭空空出一块
        if block_format.topMargin() > 0:
            no_top_margin = QTextBlockFormat()
            no_top_margin.setTopMargin(0)
            QTextCursor(document.firstBlock()).mergeBlockFormat(no_top_margin)

        # 标题与页首续行不缩进，必须在整体套用之后再逐块修正
        self.skip_first_line_indent()

        # 排版定稿后重画划线（换页/改字号/换样式都会走到这里）
        self.apply_highlight_selections()

        # 页边距：四边固定留白 + 底部按"最后一行完整"再收一次
        self.apply_page_margins()

    # --- 页边距（四边留白） ---
    def page_cut_line(self, limit):
        """本页正文的收边：返回 (最后一个完整行的行盒下沿, 这一行的行内行距)。

        行盒下沿有两个身份：它是"下一页从哪继续"的分界（翻页探测必须用它，探到更靠上的
        位置会落回本页最后一行，翻页就重复一行），也是裁切的基准线。
        行盒下沿比这一行真正的墨迹还低 `lead` 像素（行距在行盒里留下的空隙），裁切时把这
        `lead` 补回给裁切量，底部"看得见的留白"才不会白多出几像素。
        判"这一行算不算完整"用的是墨迹下沿（行盒下沿 − lead）：留白可以小到刚好等于设定值，
        不必为几像素的空隙把整整一行推给下一页。"""
        doc = self.text_edit.document()
        layout = doc.documentLayout()
        cut = None
        lead = 0
        block = doc.begin()
        while block.isValid():
            bl = block.layout()
            top = layout.blockBoundingRect(block).top()
            if top > limit:
                break
            if bl is not None:
                for i in range(bl.lineCount()):
                    line = bl.lineAt(i)
                    r = line.rect()
                    if top + r.bottom() - line.leading() <= limit:
                        cut = top + r.bottom()
                        lead = line.leading()
                    else:
                        # 这一行越过底线：整行留给下一页
                        return (cut if cut is not None else top + r.top()), lead
            block = block.next()
        return (cut if cut is not None else limit), lead

    def apply_page_margins(self, cut=True):
        """页边距（四边）：左右和顶部是固定的视口留白，底部按"本页最后一行完整"再收一次。

        分成两层是有原因的：
          - 固定框（viewportMargins 的上下左右）：滚动吃不掉，所以偷瞄用滚轮平滑滚动时
            顶部那条留白照样在（文档留白会被内容滚过去，看着就是"顶部没有页边距"）；
          - 底部再按行位置收边：正文是按几何切页的，切点落在哪一行就显示到哪，
            压在窗口下沿的那一行会被切掉半行，所以要退到最后一个完整行的下沿。
        四边量到的是同一个东西——正文墨迹：顶部/左右是固定留白，底部再多补回最后一行行盒
        里那几像素行距（见 page_cut_line），于是"看得见的底部留白 ≥ 设定值"且最小就是设定值。

        `cut=False` 给**卡片页**用：卡片是可以滚动的（长答案超过一屏），底边出现半行是正常的
        滚动现象；书页那种"退到最后一个完整行"的裁切反而会害人——实测一张 130px 高的短卡片
        被算出 261px 的下边距，视口只剩卡片那么高，窗口一缩小视口直接掉到 0。"""
        te = self.text_edit
        vm = te.viewportMargins()
        margin = self.page_margin_px()
        if te.verticalScrollBar().value() != 0:
            return   # 行矩形是文档坐标，滚动过就不是视口坐标了（翻页时会重算）
        if margin <= 0:
            # 页边距为 0：不裁边，页底就是视口下沿（完全回到没有页边距时的行为）
            self.page_content_bottom = te.viewport().height()
            if vm.left() or vm.top() or vm.right() or vm.bottom():
                te.setViewportMargins(0, 0, 0, 0)
            return
        if not cut:
            self.page_content_bottom = te.viewport().height() + vm.bottom() - margin
            if (vm.left(), vm.top(), vm.right(), vm.bottom()) != (margin, margin, margin, margin):
                te.setViewportMargins(margin, margin, margin, margin)
            return
        base_h = te.viewport().height() + vm.bottom()   # 未按页裁切时的可见高度
        if base_h <= margin * 3:
            # 窗口被压到只剩一两行：别留着上一次算出的裁切量把正文区压没
            self.page_content_bottom = base_h
            bottom = max(0, base_h - 1) if vm.bottom() >= base_h else vm.bottom()
            if (vm.left(), vm.top(), vm.right(), vm.bottom()) != (margin, margin, margin, bottom):
                te.setViewportMargins(margin, margin, margin, bottom)
            return
        cut, lead = self.page_cut_line(base_h - margin)
        # 页底裁到"最后一个完整行的墨迹下沿"（行盒下沿补掉 lead），底部看得见的留白才到位
        self.page_content_bottom = cut
        bottom = int(max(0, min(base_h - 1, base_h - cut + lead)))
        if (vm.left(), vm.top(), vm.right(), vm.bottom()) != (margin, margin, margin, bottom):
            te.setViewportMargins(margin, margin, margin, bottom)

    def set_display_text(self, text):
        """换文本的唯一入口：换完立刻套同一套排版，否则翻页会按旧排版测量。

        铺字前后都把书页字体钉一遍（`_pin_book_font`）：社区页/卡片页会把控件字体、
        文档默认字体、甚至字符自带的 charFormat 里的某几层换掉。**字符上的 charFormat
        优先级最高**——只钉前两层的话，屏幕上照样是上一页那套字（真人报的"退出社区页后
        正文变成帖子那个字体"就是这么来的，而且光看 `document().defaultFont()` 还查不出来）。
        """
        self._pin_book_font("铺字前")
        # 字符格式已在控件自己的 setPlainText 里清掉（见那里的说明），这里只管钉字体。
        self.text_edit.setPlainText(text)
        self._pin_book_font("铺字后")
        self.apply_text_format()

    # --- 本地分页渲染算法 (锚点核心) ---
    def render_local_page(self):
        if self.feed_mode:
            # 社区页是一份 HTML 文档（滚动加载），绝不能拿书页那套"切 5000 字缓冲区"来铺：
            # 滚轮、缩放、偷瞄都会拐到这里，一旦铺下去，社区页当场被书页顶掉。
            return
        if not self.is_local_mode or not self.local_full_text:
            return
        self.note_reading_activity()      # 铺书页 / 翻页 = 人在读（统计用）

        # 截取缓冲区（保证填满屏幕，取5000字足以覆盖各种屏幕）
        buffer_length = 5000
        end_buffer = min(self.local_start_index + buffer_length, len(self.local_full_text))

        display_text = self.local_full_text[self.local_start_index: end_buffer]

        self.displaying_local_text = True
        self.set_display_text(display_text)

        # 【关键】强制滚动条回顶，确保 local_start_index 对应的字符永远在第一行
        self.text_edit.verticalScrollBar().setValue(0)

        # 回顶之后再算页底裁切线：这时文档坐标和视口坐标才是一套
        self.apply_page_margins()

        # 改视口留白时 Qt 有可能顺手调一下滚动位置，再钉一次页首
        self.text_edit.verticalScrollBar().setValue(0)

    def displayed_is_local_page(self):
        """正文区里现在显示的，是不是 local_full_text 从 local_start_index 起的那一段。

        进/出安全文档、切网络书的**那一瞬间**，正文区还是上一份内容，而 local_* 已经换成
        新的了。这时按几何位置算出来的"锚点"是另一份文档里的坐标——拿它当页首就会把进度
        改坏（实测：翻到 27137 后进安全文档，last_local_pos 被写成 72；在安全文档里按老板
        键唤出一次，又被写成 0，等于把读到哪儿整段清掉）。"""
        if not (self.is_local_mode and self.local_full_text):
            return False
        shown = self.text_edit.toPlainText()
        if not shown:
            return False
        want = self.local_full_text[self.local_start_index: self.local_start_index + 24]
        n = min(24, len(shown), len(want))
        return n > 0 and shown[:n] == want[:n]

    def current_top_offset(self):
        """当前视口顶那一行第一个字，在全文里的偏移。

        没滚动过时它就是本页页首（= local_start_index）；用滚轮/偷瞄滚过之后，
        视口顶已经不是页首了——重排（改窗口大小、改字号）要认住的是**这一行**。"""
        if not (self.is_local_mode and self.local_full_text):
            return self.local_start_index
        if not self.displayed_is_local_page():
            return self.local_start_index   # 屏幕上是上一份内容，几何位置不算数
        pos = self.text_edit.cursorForPosition(QPoint(0, 0)).position()
        return max(0, min(self.local_start_index + pos, len(self.local_full_text) - 1))

    def repage_to(self, anchor):
        """把锚点（某个字符）放到页首重新铺一页。

        改窗口大小 / 改字号之后如果还从原来的 local_start_index 铺，人就被甩回本页最上面
        （看着就是"阅读进度老是跳回"）。把锚点当成新的页首，视线落点不变，
        顺带把 last_local_pos 也更新过去——重启后恢复的就是你正在看的那一行。"""
        if not (self.is_local_mode and self.local_full_text):
            return
        if not self.displayed_is_local_page():
            # 切文档的中间态：锚点属于旧文档，一个字都不许改，只按当前 local_start_index 重铺
            # （安全文档铺它自己的第 0 字，书铺快照里的原位）
            self.render_local_page()
            return
        anchor = max(0, min(int(anchor), len(self.local_full_text) - 1))
        self.local_start_index = anchor
        if not self._book_veiled():
            # 安全文档 / 背诵模式下 local_* 不是书的坐标，绝不能写进真书的进度
            self.config["last_local_pos"] = anchor
        self.render_local_page()

    def record_view_position(self, *_):
        """视线滚到哪，阅读进度就记到哪。

        本地阅读有两种滚动：翻页会推进 local_start_index，而**页内滚轮 / 偷瞄滚轮只动视口**，
        local_start_index 原地不动，要滚满 5000 字缓冲区才更新一次。只记 local_start_index
        的话，在偷瞄里滚了一屏又一屏，存档还停在缓冲区起点——重启/重新打开就"上翻"回那一行
        （实测：人在 31819 划线，存档停在 29161，差 2700 字）。这里跟着视口顶走，并延迟落盘
        （滚轮连续触发，不必每个 notch 都写一次文件）。安全文档模式下正文不是书，一个字节不记。"""
        if getattr(self, "_sync_applying", False):
            return
        if self._book_veiled() or not (self.is_local_mode and self.local_full_text):
            return
        if not self.displayed_is_local_page():
            return
        self.note_reading_activity()      # 滚了/翻页了 = 人在读（统计用）
        position = self.current_top_offset()
        if position != self.config.get("last_local_pos"):
            self.note_book_read(self.book_pos_key(self.local_file_path))
        self.config["last_local_pos"] = position
        self.progress_save_timer.start()

    # --- 核心：基于几何坐标探测下一页起始位置 ---
    def calc_next_page_start(self):
        """利用视图几何坐标，探测屏幕底部边缘的字符位置"""
        # 【新增保护】防止空内容计算
        if not self.text_edit.toPlainText():
            return 0

        viewport_h = self.text_edit.viewport().height()
        # 探测点：正文下沿（最后一个完整行的行盒下沿）再往下一点点 = 下一行的开头。
        # 不能拿视口下沿来探：为了把看得见的底部留白收到设定值，视口下沿会比行盒下沿更高
        # （落在最后一行行盒内部），探到的会是这一行本身，翻页就重复一行。
        base_y = max(viewport_h, getattr(self, "page_content_bottom", viewport_h))
        target_y = int(base_y) + 2

        cursor = self.text_edit.cursorForPosition(QPoint(0, target_y))
        next_pos_in_buffer = cursor.position()

        # 异常处理：如果一页装不满，cursor会指向文档末尾
        if next_pos_in_buffer >= len(self.text_edit.toPlainText()):
            return len(self.text_edit.toPlainText())

        return self.with_page_overlap(next_pos_in_buffer)

    def with_page_overlap(self, next_pos):
        """把下一页的起点往前挪几行，让上一页末尾的几行在新一页顶部重现。

        紧接上一页最后一行开始，视线等于直接落进陌生段落的开头，要往回找才能接上；
        退 PAGE_OVERLAP_LINES 行之后，重复的那几行本身就是接续位置的标记。

        三种情况退回原值，宁可少重叠也不能把翻页卡住：
        页首就在缓冲区开头（退无可退）、字体或窗口小到重叠超过半页、
        Qt 没能退动。
        """
        lines = clamp_config_int(self.config, "page_overlap_lines",
                                 PAGE_OVERLAP_LINES, 0, PAGE_OVERLAP_MAX)
        if lines <= 0 or next_pos <= 0:
            return next_pos

        cursor = self.text_edit.textCursor()
        cursor.setPosition(next_pos)
        cursor.movePosition(QTextCursor.Up, QTextCursor.MoveAnchor, lines)
        start = cursor.position()

        if start <= 0 or start >= next_pos:
            return next_pos
        if next_pos - start > next_pos // 2:
            return next_pos
        return start

    # --- 核心：基于反向排版探测上一页起始位置 ---
    def calc_prev_page_start(self):
        """通过加载前文并滚到底部，探测上一页的起始位置"""
        if self.local_start_index == 0:
            return 0

        self.text_edit.setUpdatesEnabled(False)
        try:
            buffer_size = 5000
            temp_start = max(0, self.local_start_index - buffer_size)
            prev_content = self.local_full_text[temp_start: self.local_start_index]

            self.displaying_local_text = True
            self.set_display_text(prev_content)

            scrollbar = self.text_edit.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())

            cursor = self.text_edit.cursorForPosition(QPoint(0, 0))
            chars_in_prev_page = len(prev_content) - cursor.position()

            real_prev_start = self.local_start_index - chars_in_prev_page

            return max(0, real_prev_start)
        finally:
            self.text_edit.setUpdatesEnabled(True)

    # --- 翻页逻辑 (即时存档 + 几何分页) ---
    def scroll_page(self, direction):
        if self.feed_mode:
            # 社区页是滚动文档，不切页；而且绝不能让书页的 local_* 被"翻页"改掉
            return
        if self.is_local_mode:
            # --- 本地模式 ---
            # 【新增保护】
            if not self.local_full_text:
                return

            if direction > 0:  # 下一页
                if self.local_start_index >= len(self.local_full_text):
                    return

                # 【防跳页】状态消息（如"已恢复进度"）可能覆盖过正文，让控件内容和当前页
                # 对不上。不核对的话，几何测量会把消息长度当成页宽，落点从此固定偏移一截
                expected = self.local_full_text[self.local_start_index: self.local_start_index + 5000]
                if self.text_edit.toPlainText() != expected:
                    self.render_local_page()

                # 几何计算本页内容量
                step = self.calc_next_page_start()
                if step == 0 and self.local_start_index < len(self.local_full_text):
                    step = 1

                self.local_page_history.append(self.local_start_index)
                self.local_start_index += step

                if self.local_start_index > len(self.local_full_text):
                    self.local_start_index = len(self.local_full_text)

                self.render_local_page()

            else:  # 上一页
                if self.local_page_history:
                    # 优先使用历史
                    self.local_start_index = self.local_page_history.pop()
                else:
                    # 无历史时，反向排版计算
                    self.local_start_index = self.calc_prev_page_start()

                self.render_local_page()

            # 【关键】即时存档（安全文档/背诵模式下绝不存档：那不是书，不能污染阅读进度）
            if not self._book_veiled():
                self.config["last_local_pos"] = self.local_start_index
                self.save_config()

    def scroll_lines(self, direction):
        """方向键 = 逐行滚动，和滚轮完全同一套（含缓冲区边沿的衔接）。

        以前上下箭头直通 `scroll_page`：按一下整页翻，翻过头只能再翻回来；
        "往上滚一点"和"往上翻一页"还是同一个动作。行数可以在配置里调
        （`arrow_scroll_lines`，默认 3 行）——**滚轮也吃这个值**。
        """
        lines = clamp_config_int(self.config, "arrow_scroll_lines",
                                 ARROW_SCROLL_LINES, 1, ARROW_SCROLL_MAX)
        self.scroll_px(int(direction) * self._lines_to_px(lines), flip=False)

    def load_config(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                    file_config = json.load(f)
                    if "page_margin_chars" not in file_config and "page_margin" in file_config:
                        # 老配置：page_margin 是像素，等拿到当前字体再换算成"字"
                        file_config["_page_margin_legacy_px"] = file_config["page_margin"]
                    self.config = {**DEFAULT_CONFIG, **file_config}
                    # 老配置的字号是**磅**，换成像素（只换一次，标记跟着写进内存，
                    # 下次保存落盘；中途退出文件里仍是磅值，同一系数再换一遍也不会叠加）。
                    migrate_font_unit(file_config, self.config)
            except:
                self.config = DEFAULT_CONFIG.copy()
        else:
            self.config = DEFAULT_CONFIG.copy()

    def book_pos_key(self, file_path):
        """按书记进度用的键：绝对路径、大小写不敏感（Windows 上同一个文件两种写法算一本）。"""
        if not file_path:
            return ""
        try:
            return os.path.normcase(os.path.abspath(file_path))
        except Exception:
            return str(file_path)

    def book_pos_for(self, file_path):
        """这本书上次读到哪（没读过就是 0）。

        表里还没有这本书时，退回老的那一个坑位（last_local_file/last_local_pos）：
        刚升级上来的配置只有那个坑位，不能让正在读的这本突然从头开始。
        """
        key = self.book_pos_key(file_path)
        table = self.config.get("local_book_positions")
        try:
            if isinstance(table, dict) and key in table:
                return max(0, int(table.get(key) or 0))
            if key and key == self.book_pos_key(self.config.get("last_local_file", "")):
                return max(0, int(self.config.get("last_local_pos") or 0))
        except (TypeError, ValueError):
            return 0
        return 0

    def _stash_book_pos(self):
        """把"这本书读到哪"记进按书索引的表（落盘前调一次）。

        以前只有一个 last_local_file/last_local_pos 坑位：换本书，那本书的位置就被写成 0，
        再切回来还是 0——等于把上一本的进度吃掉了。表只留最近 60 本（没人同时读 60 本），
        配置不会越长越大。安全文档/背诵/社区卡片那些模式 local_file_path 是空的，这里直接跳过，
        不会把不是书的坐标记进书里。
        """
        # __init__ 里可能先调过一次 save_config，那时这俩属性还没建：用 getattr 兜住
        if getattr(self, "_sync_applying", False):
            return
        if not (getattr(self, "is_local_mode", False) and getattr(self, "local_file_path", "")):
            return
        key = self.book_pos_key(self.local_file_path)
        if not key:
            return
        table = self.config.get("local_book_positions")
        if not isinstance(table, dict):
            table = {}
        try:
            pos = max(0, int(self.config.get("last_local_pos") or 0))
        except (TypeError, ValueError):
            pos = 0
        changed = key in table and table[key] != pos
        if key in table:
            del table[key]            # 重新插到末尾 = 记成"最近一次读的"
        table[key] = pos
        while len(table) > 60:
            table.pop(next(iter(table)))
        self.config["local_book_positions"] = table
        if changed:
            self.note_book_read(key)  # 保存设置不能把没读过的旧位置盖成“刚读过”

    def open_local_path(self, file_path):
        """打开一本书：位置按**这本书自己**记的算——同一本接着读，换了书切回来也接着读。"""
        self.load_local_file(file_path, target_pos=self.book_pos_for(file_path))

    # --- 本地书架（书从哪来 = 读过的 + books/ 目录；进度 = 上次读到第几个字） ---
    def shelf_dir(self):
        return os.path.join(APP_DIR, "books")

    def shelf_books(self):
        """书架上现在有什么：一列 dict，按"最近读的"排前面。"""
        table = self.config.get("local_book_positions")
        if not isinstance(table, dict):
            table = {}
        totals = self.config.get("local_book_totals")
        if not isinstance(totals, dict):
            totals = {}
        times = self.config.get("local_book_times")
        if not isinstance(times, dict):
            times = {}
        hidden = self.config.get("local_book_hidden")
        if not isinstance(hidden, list):
            hidden = []
        hidden = set(hidden)

        paths = {}
        for key in table:                       # 读过的（历史里存的是规范化路径）
            paths[key] = key
        for p in list_book_files(self.shelf_dir()):
            paths.setdefault(self.book_pos_key(p), p)

        # 位置表里存的是 normcase 过的路径（全小写）。直接拿它当书名，ASCII 文件名就成了小写，
        # 所以按目录问一次真名——每个目录只列一次，不逐本扫盘。
        real_names = {}

        def real_path(path):
            folder, name = os.path.split(path)
            if folder not in real_names:
                try:
                    real_names[folder] = {n.lower(): n for n in os.listdir(folder)}
                except Exception:
                    real_names[folder] = {}
            return os.path.join(folder, real_names[folder].get(name.lower(), name))

        rows = []
        for key, path in paths.items():
            if key in hidden:
                continue                    # 移出过的书：目录里还有也不显示
            path = real_path(path)
            if not os.path.exists(path):
                continue                        # 文件没了就不在书架上（不留空壳）
            if os.path.splitext(path)[1].lower() not in BOOK_EXTS:
                continue
            try:
                total = int(totals.get(key, 0) or 0)
            except (TypeError, ValueError):
                total = 0
            pos = self.book_pos_for(path)
            try:
                last = float(times.get(key, 0) or 0)
            except (TypeError, ValueError):
                last = 0.0
            rows.append({
                "key": key,
                "path": path,
                "title": os.path.splitext(os.path.basename(path))[0],
                "pos": pos,
                "total": total,
                "pct": (100.0 * min(pos, total) / total) if total > 0 else None,
                "when": when_text(last),
                "last": last,
                "tip": ("读到第 %d 字 / 共 %d 字" % (pos, total)) if total else "字数还没算出来",
            })
        rows.sort(key=lambda r: (-r["last"], r["title"]))
        return rows

    def apply_shelf_totals(self, totals):
        """书架线程算出来的字数落盘（下次开书架不用重算）。"""
        if not isinstance(totals, dict) or not totals:
            return
        table = self.config.get("local_book_totals")
        if not isinstance(table, dict):
            table = {}
        for k, n in totals.items():
            try:
                n = int(n)
            except (TypeError, ValueError):
                continue
            if n > 0:
                table[k] = n
        self.config["local_book_totals"] = table
        self.save_config()

    def on_shelf_totals(self, totals):
        """后台把字数算回来了：落盘；书架窗口还开着就原地刷新一次。"""
        self.apply_shelf_totals(totals)
        dlg = getattr(self, "shelf_dialog", None)
        try:
            if dlg is not None and dlg.isVisible():
                dlg.refresh_from_config()
        except Exception:
            pass

    def scan_shelf_totals(self, items):
        """补算"这本书一共多少字"（epub 要解压，几本就能卡一下，所以放线程里）。

        书架窗口不等它：先把没算过的写成 `--`，算完从信号回来再刷一次。
        """
        items = list(items)
        if not items:
            return

        def work():
            out = {}
            for key, path in items:
                n = len(read_book_text_quietly(path))
                if n > 0:
                    out[key] = n
            if out:
                self.shelf_totals_signal.emit(out)

        threading.Thread(target=work, daemon=True).start()

    def note_book_opened(self, path, total):
        if getattr(self, "stats_data", None) is not None:
            self._stats_flush("换书")
        """一本书刚被打开：记下它的字数和"上次读的时间"。"""
        key = self.book_pos_key(path)
        if not key:
            return
        # 又打开它 = 收回「移出书架」的意思
        hidden = self.config.get("local_book_hidden")
        if isinstance(hidden, list) and key in hidden:
            self.config["local_book_hidden"] = [k for k in hidden if k != key]
        if total:
            table = self.config.get("local_book_totals")
            if not isinstance(table, dict):
                table = {}
            table[key] = int(total)
            self.config["local_book_totals"] = table
        # 启动时恢复旧书不代表刚读过这个位置，否则会压过手机较新的进度。
        times = self.config.get("local_book_times")
        if not isinstance(times, dict):
            times = {}
        times.setdefault(key, 0.0)
        self.config["local_book_times"] = times

    def note_book_read(self, key):
        if not key:
            return
        times = self.config.get("local_book_times")
        if not isinstance(times, dict):
            times = {}
        times[key] = time.time()
        while len(times) > SHELF_KEEP:
            times.pop(next(iter(times)))
        self.config["local_book_times"] = times

    # --- 阅读统计：心跳 → 会话 → 日账 ---
    def note_reading_activity(self):
        """有人动了（翻页 / 滚轮 / 打开书）：统计认为"人正看着"。"""
        if getattr(self, "_sync_applying", False):
            return
        try:
            self.stats_active_ts = time.monotonic()
        except Exception:
            pass

    def _stats_can_count(self):
        """此刻算不算在读：窗口真露着、屏幕上真是书。"""
        try:
            if not self.isVisible():
                return False
            if self.feed_mode or self.review_mode:
                return False
            if not (self.is_local_mode and self.local_full_text):
                return False
            if self._book_veiled():        # 安全文档 / 隐形背诵：正文不是书
                return False
            if not self.displayed_is_local_page():
                return False
        except Exception:
            return False
        return True

    def _stats_book_title(self):
        try:
            path = self.local_file_path or ""
            return os.path.splitext(os.path.basename(path))[0] or path
        except Exception:
            return ""

    def _stats_page_chars(self):
        """当前版式下一屏大概多少字：判"这一拍是翻页还是跳转"的门槛。

        只探几何，不改任何状态。拿不到（没排版 / 空正文）就返回 0，让门槛退回
        `reading_stats.MIN_JUMP_CHARS`。
        """
        try:
            return max(0, int(self.calc_next_page_start()))
        except Exception:
            return 0

    def _stats_tick(self):
        """5 秒一拍：在读就累加，人走了就收场。"""
        if not self._stats_can_count():
            self._stats_flush("离开了书页")
            return
        now = time.monotonic()
        gap = now - (self.stats_active_ts or now)
        # 停了先**停止计时**，但别急着收场：收早了会话就碎成一片（真人 2026-11-10 提的）。
        # 真收场要等断得够久（SESSION_GAP_SEC=15 分钟），那时候它本来就该算另一场了。
        if gap > reading_stats.SESSION_GAP_SEC:
            self._stats_flush("停了挺久")
            return
        if gap > reading_stats.IDLE_SEC:
            return
        key = self.book_pos_key(self.local_file_path)
        if not key:
            return
        pos = self.current_top_offset()
        session = self.stats_session
        if not session or session.get("key") != key:
            if session:
                self._stats_flush("换书")
            session = {"key": key, "title": self._stats_book_title(), "start": time.time(),
                       "sec": 0.0, "chars": 0.0, "pos": int(pos), "ticks": [],
                       "jumped": 0, "jumped_chars": 0, "saved": time.time()}
            self.stats_session = session
        delta = max(0, int(pos) - int(session.get("pos") or 0))
        session["pos"] = int(pos)
        # 往前挪了一页半以上 = 点目录 / 点脚注 / 搜索 / 恢复进度，不是读（见 reading_stats 顶部口径）。
        # 以前不分这个：一本 146 章的书 25 分钟记成 6.5 万字，而同期进度只推进了 3 千多字。
        counted, is_jump = reading_stats.count_forward(delta, self._stats_page_chars())
        if is_jump:
            session["jumped"] = int(session.get("jumped") or 0) + 1
            session["jumped_chars"] = int(session.get("jumped_chars") or 0) + int(delta)
        session["sec"] += reading_stats.TICK_SEC
        session["chars"] += counted
        _now_wall = time.time()
        session["last"] = _now_wall        # 真实结束时间：合并会话 / 画时间线都要它
        # 场内每一个"在读数"的落点，收场时能算出中间歇了多久（画时间线要这个）
        session.setdefault("ticks", []).append(_now_wall)
        if not session.get("title"):
            session["title"] = self._stats_book_title()
        # 一分钟落一次盘：被强杀也不至于丢掉整场。
        # 一场现在可能有一两小时，光攒着太危险，所以定期把这一场写进账本再接着开：
        # 下一个 span 会在 15 分钟内并回同一场（间隔 ≈ 0，不记空隙），会话表里仍是一场。
        # 按"这一场"计时（session["saved"]）：不能用进程级的全局时间戳——开场时它可能还是 0，
        # 拿它当基准会让第一拍就触发落盘，一场被切成 5 秒一段（这坑踩过）。
        if (time.time() - float(session.get("saved") or session.get("start") or 0.0) >= 60
                and float(session.get("sec") or 0) >= reading_stats.MIN_SESSION_SEC):
            session["saved"] = time.time()
            self._stats_flush("定期落盘")

    def _stats_flush(self, reason=""):
        """收一场：写进日账 / 书账 / 会话表，再落盘。返回是否真写了一笔。"""
        session = self.stats_session
        self.stats_session = None
        # 不在这里清 stats_active_ts：清掉的话，本拍刚判定的「换书」会顺手把活跃时间抹了，
        # 下一拍立刻当成闲着，一场就只剩 5 秒（这坑就是这么踩出来的）。
        # 闲着那一拍之所以能停住，是因为 active_ts 本来就老了，不需要谁去清。
        if not session or float(session.get("sec") or 0) <= 0:
            return False
        start = session.get("start") or time.time()
        ticks = [float(x) for x in (session.get("ticks") or [])]
        gaps = []
        for _a, _b in zip(ticks, ticks[1:]):
            pause = _b - _a - reading_stats.TICK_SEC
            if pause > reading_stats.IDLE_SEC:
                gaps.append([_a - start + reading_stats.TICK_SEC, pause])
        chars, capped = reading_stats.clamp_chars(session.get("chars") or 0,
                                                  session.get("sec") or 0)
        reading_stats.add_span(self.stats_data, session.get("key") or "",
                               session.get("title") or "",
                               start,
                               session.get("sec") or 0,
                               chars,
                               end_ts=session.get("last") or time.time(),
                               gaps=gaps)
        self._stats_commit()
        if reason == "定期落盘":
            return True
        extra = ""
        if session.get("jumped"):
            extra += "，跳过 %d 次跳转（共 %s没算）" % (
                int(session["jumped"]), fmt_words(session.get("jumped_chars") or 0))
        if capped:
            extra += "，按 1200 字/分封顶砍掉一些"
        log_event("阅读统计：记一场 %s（%s，%s%s）" % (
            reading_stats.fmt_duration(session.get("sec")),
            reason or "结束", fmt_words(chars), extra))
        return True

    def _stats_commit(self):
        ok = reading_stats.save(stats_path(), self.stats_data)
        try:
            self.sync_kick("stats")
        except Exception:
            pass
        return ok

    def forget_book(self, path):
        """从书架移出：位置/字数/时间三本账一起删，文件本身不动。

        books/ 目录里的书删账之后还会被目录重新扫出来，所以再加一条"隐藏"记录；
        下次真的打开它，note_book_opened 会把这条收回——移出不是删除。
        """
        key = self.book_pos_key(path)
        if not key:
            return
        for name in ("local_book_positions", "local_book_totals", "local_book_times"):
            table = self.config.get(name)
            if isinstance(table, dict):
                table.pop(key, None)
        hidden = self.config.get("local_book_hidden")
        if not isinstance(hidden, list):
            hidden = []
        if key not in hidden:
            hidden.append(key)
            while len(hidden) > SHELF_KEEP:
                hidden.pop(0)
        self.config["local_book_hidden"] = hidden
        self.save_config()

    def open_local_shelf(self):
        """📚 本地书架：双击一本就接着上次读到的地方读。"""
        if self.sync_configured():
            self.sync_now(reason="打开书架")
        try:
            os.makedirs(self.shelf_dir(), exist_ok=True)   # 空目录也留着：往里扔书就上架
        except Exception:
            pass
        was_auto = self.config.get("auto_mode")
        if was_auto:
            self.setWindowOpacity(0.95)
            self.content_frame.setStyleSheet(f"background-color: {self.config['bg_color']};")
            self.content_frame.set_mode(False)
        dialog = LocalShelfDialog(self, self)
        self.shelf_dialog = dialog                 # 字数算回来时找得到它，原地刷新
        chosen = None
        try:
            if dialog.exec_() == QDialog.Accepted:
                chosen = dialog.selected
        finally:
            self.shelf_dialog = None
            dialog.deleteLater()
        self.apply_style()
        if chosen and chosen.get("path"):
            self.open_local_path(chosen["path"])

    def save_config(self):
        try:
            self._stash_book_pos()
            self.config["window_width"] = self.width()
            self.config["window_height"] = self.height()
            with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.config, f, indent=4)
        except Exception as e:
            print(f"Failed to save config: {e}")
        try:
            self.sync_kick("config")
        except Exception:
            pass

    def on_update_text_safe(self, text, is_bottom):
        self.displaying_local_text = False
        self.set_display_text(text)
        if "加载" in text or "连接" in text or "失败" in text:
            return

        scrollbar = self.text_edit.verticalScrollBar()
        if is_bottom:
            scrollbar.setValue(scrollbar.maximum())
        else:
            scrollbar.setValue(0)

    def refresh_hotkeys(self):
        hotkey_str = self.config.get("boss_key", "Esc")
        peek_key_str = self.config.get("peek_key", "ctrl+e")
        safe_key_str = (self.config.get("safe_key", "ctrl+alt+d") or "").strip()
        review_key_str = (self.config.get("anki_key", "ctrl+alt+a") or "").strip()
        feed_key_str = (self.config.get("feed_key", "ctrl+alt+f") or "").strip()
        lowkey_key_str = (self.config.get("lowkey_key", "e") or "").strip()
        solid_key_str = (self.config.get("solid_key", "ctrl+alt+b") or "").strip()
        taken = set()
        try:
            keyboard.unhook_all()   # 只拆 keyboard 库自己的钩子；偷瞄/背诵的 ctypes 钩子是独立管理的
        except Exception as e:
            log_event(f"热键解绑失败: {e}")

        def _reg_global(key_str, callback, label):
            """注册一个全局热键，返回是否成功。失败（极少见）时由窗口内 QShortcut 兜底。"""
            low = (key_str or "").strip().lower()
            if not low:
                return False
            if low in taken:
                log_event(f"{label}热键与已有热键重复，已跳过: {key_str}")
                return False
            try:
                keyboard.add_hotkey(key_str, callback)
                taken.add(low)
                return True
            except Exception as e:
                log_event(f"{label}热键注册失败: {e}")
                return False

        # **四个模式键都注册成全局热键**：老板键、偷瞄、安全文档、背诵。窗口不在前台时也得
        # 能按——尤其老板键，窗口藏起来之后它更不可能是前台窗口，只能靠全局热键叫回来。
        # 库的回调跑在 keyboard 库自己的分发线程上（那里不能碰界面），所以一律发信号回主线程。
        g_boss = _reg_global(hotkey_str, self.on_global_hotkey_triggered, "老板键")
        g_peek = _reg_global(peek_key_str, self.on_peek_hotkey_triggered, "偷瞄")
        g_safe = _reg_global(safe_key_str, self.on_safe_hotkey_triggered, "安全文档")
        g_review = _reg_global(review_key_str, self.on_review_hotkey_triggered, "背诵")
        g_feed = _reg_global(feed_key_str, self.on_feed_hotkey_triggered, "社区")
        _lowkey_bare = bool(lowkey_key_str) and "+" not in lowkey_key_str and len(lowkey_key_str) == 1
        if _lowkey_bare:
            # 单个字母不能挂全局钩子（那样在任何程序里打出它都会翻一次图），也不建 QShortcut
            # （那会把输入框里的字母吃掉）；交给社区页自己的按键处理，见 on_feed_key。
            g_lowkey = False
            if getattr(self, "_lowkey_note", None) != lowkey_key_str:
                self._lowkey_note = lowkey_key_str
                log_event("无图键是单个字母（%s）：只在窗口里有焦点、且在社区页时生效"
                          % lowkey_key_str)
        else:
            g_lowkey = _reg_global(lowkey_key_str, self.on_lowkey_hotkey_triggered, "无图")
        g_solid = _reg_global(solid_key_str, self.on_solid_hotkey_triggered, "实色")
        # 松键回调也重挂一遍（unhook_all 会把它一起拆掉）：热键"同一下只认第一次"靠它复位。
        try:
            keyboard.on_release(self.on_hotkey_release)
        except Exception as e:
            log_event(f"松键监听注册失败: {e}")
        # 每一下按键的探活 + 擦卡键（见 hotkey_hook_probe）。用 suppress=True 才是**在匹配热键
        # 之前**执行的那一批：擦掉卡住的 Win 之后，这同一按键就能正常匹配上。
        try:
            keyboard.hook(self.hotkey_hook_probe, suppress=True)
        except Exception as e:
            log_event(f"按键探活钩子注册失败: {e}")
        # 物理兜底表：钩子被摘掉时由 poll_hotkeys 顶上。单个字母的无图键不进表——
        # 那会让"在任何地方打一个 e"都翻一次图，它本来就只该在窗口里生效。
        _poll_pairs = [("老板键", hotkey_str, self.on_global_hotkey_triggered),
                       ("偷瞄", peek_key_str, self.on_peek_hotkey_triggered),
                       ("安全文档", safe_key_str, self.on_safe_hotkey_triggered),
                       ("背诵", review_key_str, self.on_review_hotkey_triggered),
                       ("社区", feed_key_str, self.on_feed_hotkey_triggered),
                       ("实色", solid_key_str, self.on_solid_hotkey_triggered)]
        if not _lowkey_bare:
            _poll_pairs.append(("无图", lowkey_key_str, self.on_lowkey_hotkey_triggered))
        _poll = []
        for _tag, _kstr, _cb in _poll_pairs:
            _parsed = self._parse_poll_key(_kstr)
            if _parsed:
                _poll.append((_tag, _parsed, _cb))
        self.hotkey_poll_keys = _poll
        self.hotkey_poll_state = {}
        _note = "、".join("%s %s" % (_tag, _kstr) for _tag, _kstr, _cb in _poll_pairs
                          if self._parse_poll_key(_kstr))
        if _note and getattr(self, "_poll_note", None) != _note:
            self._poll_note = _note
            log_event("钩子掉了也能叫回来（物理兜底盯着）: " + _note)
        # 说明：全局热键和 QShortcut 只能留一条路。两条都留的话，窗口是前台时同一个键会被
        # 触发两次（老板键收起又立刻弹出），所以下面只在"全局注册失败"时才建 QShortcut。
        try:
            if self.local_shortcut:
                self.local_shortcut.setKey(QKeySequence())
                self.local_shortcut = None
            if not g_boss:
                self.local_shortcut = QShortcut(QKeySequence(hotkey_str), self)
                self.local_shortcut.setAutoRepeat(False)   # 按住不放时 Qt 也会重复触发同一个快捷键
                self.local_shortcut.activated.connect(lambda: self.toggle_window("shortcut"))
        except:
            pass
        try:
            if self.peek_shortcut:
                self.peek_shortcut.setKey(QKeySequence())
                self.peek_shortcut = None
            if not g_peek:
                self.peek_shortcut = QShortcut(QKeySequence(peek_key_str), self)
                self.peek_shortcut.setAutoRepeat(False)
                self.peek_shortcut.activated.connect(self.toggle_peek)
        except:
            pass
        try:
            if self.safe_shortcut:
                self.safe_shortcut.setKey(QKeySequence())
                self.safe_shortcut = None
            if not g_safe and safe_key_str:
                self.safe_shortcut = QShortcut(QKeySequence(safe_key_str), self)
                self.safe_shortcut.setAutoRepeat(False)
                self.safe_shortcut.activated.connect(self.toggle_safe_mode)
        except:
            pass
        try:
            if self.review_shortcut:
                self.review_shortcut.setKey(QKeySequence())
                self.review_shortcut = None
            if not g_review and review_key_str:
                self.review_shortcut = QShortcut(QKeySequence(review_key_str), self)
                self.review_shortcut.setAutoRepeat(False)
                self.review_shortcut.activated.connect(self.toggle_review_mode)
        except:
            pass
        try:
            if self.feed_shortcut:
                self.feed_shortcut.setKey(QKeySequence())
                self.feed_shortcut = None
            if not g_feed and feed_key_str:
                self.feed_shortcut = QShortcut(QKeySequence(feed_key_str), self)
                self.feed_shortcut.setAutoRepeat(False)
                self.feed_shortcut.activated.connect(self.toggle_feed_mode)
        except:
            pass

        try:
            if self.lowkey_shortcut:
                self.lowkey_shortcut.setKey(QKeySequence())
                self.lowkey_shortcut = None
            if not g_lowkey and lowkey_key_str and not _lowkey_bare:
                self.lowkey_shortcut = QShortcut(QKeySequence(lowkey_key_str), self)
                self.lowkey_shortcut.setAutoRepeat(False)
                self.lowkey_shortcut.activated.connect(self.toggle_lowkey)
        except:
            pass

        try:
            if self.solid_shortcut:
                self.solid_shortcut.setKey(QKeySequence())
                self.solid_shortcut = None
            if not g_solid and solid_key_str:
                self.solid_shortcut = QShortcut(QKeySequence(solid_key_str), self)
                self.solid_shortcut.setAutoRepeat(False)
                self.solid_shortcut.activated.connect(self.toggle_solid_bg)
        except:
            pass

        # 划线与书签的窗口内快捷键，只注册一次（老板键看门狗会反复调 refresh_hotkeys）
        if getattr(self, "marks_shortcuts", None) is None:
            try:
                self.marks_shortcuts = [
                    QShortcut(QKeySequence("Ctrl+B"), self, activated=self.toggle_bookmark),
                    QShortcut(QKeySequence("Ctrl+L"), self,
                              activated=lambda: self.open_reading_marks(1)),
                ]
            except Exception:
                self.marks_shortcuts = []

    # 热键"重复流"中断多久算这一下按完了（秒）。按住不放时系统每 30~60 毫秒来一次重复，
    # 而 Windows 的**首次重复延迟**大约 0.5 秒——所以这个值必须比 0.5 大，1.0 秒足够稳。
    HOTKEY_REPEAT_MAX = 1.0

    def hotkey_is_repeat(self, tag, key_str):
        """同一下按键只认第一次。**True = 这一下是按住不放的系统重复，丢掉。**

        按住键不放时 Windows 会一直重复发 keydown（自动重复），`keyboard` 库的热键也就跟着
        连发：老板键会被连点成"显示-隐藏-显示-隐藏"，在用户眼里就是**唤出时闪一下又不见了**
        （2026-10-16 实测：按住 ctrl+s 一下 = 12 次触发）。原来只有 0.3 秒的时间防连击，
        挡不住隔了 0.3 秒以后的重复。

        判据是"**这一下按的那个键松开了没有**"：`on_hotkey_release`（keyboard 库的松键回调）
        负责清标记。所以按一下、按多久、连按多快都不误伤，只把"没松手"的重复挡掉。
        跑在库的分发线程上，只碰纯 Python 状态，不碰界面、不开定时器。
        """
        trig = (key_str or "").lower().replace(" ", "").split("+")[-1]
        if not trig:
            return False
        gate = getattr(self, "_hotkey_gate", None)
        if gate is None:
            return False
        if gate.get(tag) == trig:
            # 只要"重复流"还在（每次重复的间隔远小于这个阈值），就把闸门续期——
            # 按住多久都只算一下。真的停下来了（松手，或松键回调丢了之后键早就不动了），
            # 阈值一过，下一次按下就是新的一下：绝不会把热键永久锁死。
            if time.time() - self._hotkey_gate_at.get(tag, 0.0) < self.HOTKEY_REPEAT_MAX:
                self._hotkey_gate_at[tag] = time.time()
                return True
        gate[tag] = trig
        self._hotkey_gate_at[tag] = time.time()
        return False

    def on_hotkey_release(self, event):
        """keyboard 库的松键回调：把"这一下按过了"的标记清掉，下一次按下才算新的一下。

        同样跑在库的分发线程上：只用纯 Python 状态，绝不碰界面、绝不开定时器。
        """
        name = (getattr(event, "name", "") or "").lower()
        if not name:
            return
        gate = getattr(self, "_hotkey_gate", None)
        if not gate:
            return
        for tag in [t for t, k in list(gate.items()) if k == name]:
            gate.pop(tag, None)
            self._hotkey_gate_at.pop(tag, None)

    def on_global_hotkey_triggered(self):
        # 这四个回调都跑在 keyboard 库的分发线程上，那里没有兜底 try：回调抛异常（比如日志
        # 写盘失败）会把分发线程直接打死，此后线程活着、listening 仍是 True，热键却一个都不响。
        # 所以自己兜住，绝不把异常抛回库里。
        try:
            if self.hotkey_is_repeat("boss", self.config.get("boss_key", "")):
                return
            log_event(f"老板键触发 boss_key={self.config.get('boss_key')}")
            self.hotkey_signal.emit()
        except Exception as e:
            try:
                log_event(f"老板键回调异常: {e}")
            except Exception:
                pass

    def on_peek_hotkey_triggered(self):
        try:
            if self.hotkey_is_repeat("peek", self.config.get("peek_key", "")):
                return
            self.peek_hotkey_signal.emit()
        except Exception as e:
            try:
                log_event(f"偷瞄键回调异常: {e}")
            except Exception:
                pass

    def on_safe_hotkey_triggered(self):
        try:
            if self.hotkey_is_repeat("safe", self.config.get("safe_key", "")):
                return
            log_event("安全文档热键触发")
            self.safe_hotkey_signal.emit()
        except Exception as e:
            try:
                log_event(f"安全文档键回调异常: {e}")
            except Exception:
                pass

    def on_review_hotkey_triggered(self):
        try:
            if self.hotkey_is_repeat("review", self.config.get("anki_key", "")):
                return
            log_event("隐形背诵热键触发")
            self.review_hotkey_signal.emit()
        except Exception as e:
            try:
                log_event(f"背诵键回调异常: {e}")
            except Exception:
                pass

    def on_feed_hotkey_triggered(self):
        try:
            if self.hotkey_is_repeat("feed", self.config.get("feed_key", "")):
                return
            log_event("社区统一流热键触发")
            self.feed_hotkey_signal.emit()
        except Exception as e:
            try:
                log_event(f"社区键回调异常: {e}")
            except Exception:
                pass

    def on_solid_hotkey_triggered(self):
        try:
            if self.hotkey_is_repeat("solid", self.config.get("solid_key", "")):
                return
            log_event("实色开关热键触发")
            self.solid_hotkey_signal.emit()
        except Exception as e:
            try:
                log_event(f"实色键回调异常: {e}")
            except Exception:
                pass

    def on_lowkey_hotkey_triggered(self):
        try:
            if self.hotkey_is_repeat("lowkey", self.config.get("lowkey_key", "")):
                return
            log_event("无图开关热键触发")
            self.lowkey_hotkey_signal.emit()
        except Exception as e:
            try:
                log_event(f"无图键回调异常: {e}")
            except Exception:
                pass

    def register_session_notification(self):
        """让窗口收到锁屏/解锁通知（WM_WTSSESSION_CHANGE）——解锁后热键自愈的触发点。"""
        try:
            if not ctypes.windll.wtsapi32.WTSRegisterSessionNotification(
                    int(self.winId()), NOTIFY_FOR_THIS_SESSION):
                raise ctypes.WinError(ctypes.get_last_error())
            log_event("已注册会话通知（锁屏解锁后自动重挂全局热键）")
        except Exception as e:
            log_event(f"会话通知注册失败（只能靠看门狗定期重挂）: {e}")

    def clear_stuck_keys(self):
        """擦掉"其实早松开了、库却以为还按着"的键——锁屏后热键全失灵的真凶。

        锁屏（Win+L）那一刻输入进了 Winlogon 的安全桌面，低级钩子收不到 KEY_UP，于是 Win
        永远留在 keyboard 库的 `_pressed_events` 里。而热键匹配用的是"当前按下键的排序元组"
        （库内部 `tuple(sorted(_pressed_events))` 去查 `nonblocking_hotkeys`），多一个 Win
        就永远匹配不上 ctrl+d / ctrl+e / ctrl+alt+d——于是老板键、偷瞄键、安全文档键一起失灵，
        只剩托盘能用；而线程还活着、listening 仍是 True，看门狗光看状态查不出任何异常。
        解锁和每次例行重挂时都清一遍（顺手把库里另一份"逻辑按下"表也清了）。"""
        cleared = []
        lock = getattr(keyboard, "_pressed_events_lock", None)
        for name in ("_pressed_events", "_logically_pressed_keys"):
            state = getattr(keyboard, name, None)
            if not isinstance(state, dict) or not state:
                continue
            names = "、".join(self._scan_name(sc) for sc in sorted(state))
            cleared.append(f"{names}（{name}）")
            try:
                if lock is not None:
                    with lock:
                        state.clear()
                else:
                    state.clear()
            except Exception:
                pass
        if cleared:
            log_event("清掉卡住的按键状态（锁屏时松开的键没收到事件）: " + ", ".join(cleared))

    # 扫描码 → 人看得懂的名字（常见的那个几个；其余显示 16 进制，够定位）
    _SCAN_NAMES = {
        0x2A: "左Shift", 0x36: "右Shift", 0x1D: "Ctrl", 0x38: "Alt",
        0x5B: "左Win", 0x5C: "右Win", 0x3A: "CapsLock", 0x39: "空格",
        0x1C: "回车", 0x0E: "退格", 0x0F: "Tab", 0x01: "Esc",
    }
    # 修饰键的扫描码 → 要查的虚拟键（Ctrl/Shift/Alt 用"左右合并"的 VK，Win 要分左右）
    _SCAN_TO_VK = {
        0x2A: (0x10,), 0x36: (0x10,),                      # Shift
        0x1D: (0x11,),                                     # Ctrl
        0x38: (0x12,),                                     # Alt
        0x5B: (0x5B,), 0x5C: (0x5C,),                      # Win
    }

    def _scan_name(self, scan_code):
        try:
            return self._SCAN_NAMES.get(int(scan_code) & 0xFF, "0x%02X" % (int(scan_code) & 0xFF))
        except Exception:
            return str(scan_code)

    _POLL_MODS = {
        "ctrl": (0x11,), "control": (0x11,),          # VK_CONTROL：左右合起来算
        "shift": (0x10,),                             # VK_SHIFT
        "alt": (0x12,), "menu": (0x12,),              # VK_MENU
        "win": (0x5B, 0x5C), "windows": (0x5B, 0x5C), "cmd": (0x5B, 0x5C),
        "super": (0x5B, 0x5C),
    }

    def _vk_of_key(self, name):
        """键名 → 虚拟键码。借库自己的扫描码表，再问 Windows 换算，不手写一整张键表。"""
        try:
            scans = keyboard.key_to_scan_codes(name, False) or ()
        except Exception:
            return None
        for sc in scans:
            try:
                vk = int(ctypes.windll.user32.MapVirtualKeyW(int(sc), 1))   # 扫描码 → VK
            except Exception:
                vk = 0
            if vk:
                return vk
        return None

    def _parse_poll_key(self, key_str):
        """'ctrl+s' → (修饰键 VK 组, 主键 VK)；认不出返回 None（宁可不轮询，也不瞎按）。"""
        parts = [p.strip().lower() for p in (key_str or "").split("+") if p.strip()]
        if not parts:
            return None
        mods = []
        main = None
        for p in parts:
            if p in self._POLL_MODS:
                mods.append(self._POLL_MODS[p])
            else:
                main = p
        if main is None:
            return None
        vk = self._vk_of_key(main)
        if not vk:
            return None
        return (tuple(mods), vk)

    def _physically_down(self, vks):
        """这几个虚拟键现在是不是真按着（硬件状态，跟钩子无关）。"""
        u = ctypes.windll.user32
        return any(u.GetAsyncKeyState(int(v)) & 0x8000 for v in vks)

    def hotkey_hook_probe(self, event=None):
        """每一下按键都走一遍（注册成库的 blocking hook，回调线程里执行）。

        干两件事：
        1. 记时间——`poll_hotkeys` 靠它判断钩子还活没活着；
        2. **顺手擦掉卡住的修饰键**：锁屏那一刻 Win 的松键事件进了安全桌面，库以为 Win 还按着，
           于是 ctrl+s / ctrl+e / ctrl+alt+d 全匹配不上。以前只能等看门狗（最多 90 秒）或解锁
           通知；现在每一下按键都对照物理状态核一遍，**解锁后第一下就能用**。
        必须返回 True：返回假值等于把这个按键从系统里吞掉，全系统的键盘都会失灵。
        """
        try:
            self._hook_seen_at = time.time()
            scan = getattr(event, "scan_code", None)
            state = getattr(keyboard, "_pressed_events", None)
            if isinstance(state, dict) and state:
                stale = [k for k in list(state.keys())
                         if k != scan and (int(k) & 0xFF) in self._SCAN_TO_VK
                         and not self._physically_down(self._SCAN_TO_VK[int(k) & 0xFF])]
                if stale:
                    lock = getattr(keyboard, "_pressed_events_lock", None)
                    for k in stale:
                        try:
                            if lock is not None:
                                with lock:
                                    state.pop(k, None)
                            else:
                                state.pop(k, None)
                        except Exception:
                            pass
                    log_event("按下时发现卡住的修饰键，已擦掉: "
                              + "、".join(self._scan_name(k) for k in stale))
        except Exception:
            pass
        return True

    def poll_hotkeys(self):
        """物理轮询兜底：钩子被摘掉了，老板键也得能把窗口叫回来。

        WH_KEYBOARD_LL 一旦被 Windows 在回调超时后摘掉，keyboard 库毫不知情；等看门狗重挂
        最多 90 秒，这段时间按老板键就是"叫不回来"。GetAsyncKeyState 查的是物理键位，钩子没了
        它照样准。钩子活着时两条路会看到同一下，靠 hotkey_is_repeat 与 0.3 秒去抖只走一次；
        "按着不放"靠上升沿只算一下。
        顺带自检：轮询都看到按下了、钩子却一秒内没收到任何键 → 钩子瞎了，立刻重挂。
        """
        if not self.hotkey_poll_keys:
            return
        try:
            for tag, parsed, callback in self.hotkey_poll_keys:
                mods, vk = parsed
                down = self._physically_down((vk,)) and all(
                    self._physically_down(m) for m in mods)
                was = self.hotkey_poll_state.get(tag, False)
                self.hotkey_poll_state[tag] = down
                if not (down and not was):
                    continue
                if time.time() - self._hook_seen_at > 1.0:
                    # 钩子本该在按下的那一刻记时间；过去一秒还没记 = 它瞎了
                    log_event("热键钩子没反应，改用物理轮询（%s）" % tag)
                    QTimer.singleShot(60, lambda: self.recover_hotkeys("钩子没响应"))
                callback()
        except Exception:
            pass

    def recover_hotkeys(self, reason=""):
        """把全局热键整套重挂一遍。

        锁屏解锁、监听线程死掉、钩子被系统摘掉，最后都走这里。两件事：先擦掉卡住的按键
        状态（见 clear_stuck_keys），再重挂热键。偷瞄模式的 ctypes 钩子是另一套
        （unhook_all 拆不到它），在偷瞄状态下一并重挂。reason 为空表示这是看门狗的例行
        静默重挂，不往日志里写——免得日志被心跳刷满。"""
        try:
            self.clear_stuck_keys()
            self.refresh_hotkeys()
            if self.peek_mode:
                self.peek_input_hook.install(self.config.get("peek_key", "ctrl+e"))
            if reason:
                log_event(f"全局热键已重挂（{reason}）")
        except Exception as e:
            log_event(f"重挂全局热键失败: {e}")

    def check_hotkeys_alive(self):
        """老板键看门狗。两种病都得治：

        1. 监听线程死了 / 根本没在监听 → 立刻重挂（老逻辑，锁屏、睡眠、钩子被强拆后常见）。
        2. **看起来一切正常也要定期重挂**——这才是"锁屏解锁后 cd/ce 全失灵、托盘却还能用"的真凶：
           Windows 对低级钩子有 LowLevelHooksTimeout（默认 300ms），回调被卡超时就把
           WH_KEYBOARD_LL **悄悄摘掉**，而 keyboard 库毫不知情（listening 仍是 True、线程
           还活着），光查状态永远查不出来。所以每两拍（约 90 秒）无条件重挂一次，
           代价是重挂瞬间几毫秒内的按键可能漏一次热键（按键本身照常进别的程序）。"""
        try:
            listener = getattr(keyboard, "_listener", None)
            if listener is None or not listener.listening:
                self.recover_hotkeys("监听未在运行")
                return
            thread = getattr(listener, "listening_thread", None)
            if thread is not None and not thread.is_alive():
                self.recover_hotkeys("监听线程已死")
                return
            # 分发线程：真正把事件派给热键回调的是 processing_thread，它里面没有兜底 try，
            # 回调抛异常就会把它打死——此后线程活着、listening 还是 True，热键却一个都不响。
            proc = getattr(listener, "processing_thread", None)
            if proc is not None and not proc.is_alive():
                log_event("热键分发线程已死，重新拉起")
                self.restart_dispatch_thread(listener)
                self.recover_hotkeys("分发线程已死")
                return
            self.hotkey_reregister_tick += 1
            if self.hotkey_reregister_tick >= 2:
                self.hotkey_reregister_tick = 0
                self.recover_hotkeys()
        except Exception as e:
            log_event(f"热键看门狗异常: {e}")

    def restart_dispatch_thread(self, listener):
        """processing_thread 死了就补一条（直接改 listening 会让钩子线程也重启，反而装出两个钩子）。"""
        try:
            queue = getattr(listener, "queue", None)
            if queue is not None:      # 先把积压的事件倒掉，免得补上来的线程把旧按键重新触发一遍
                for _ in range(10000):
                    try:
                        queue.get_nowait()
                    except Exception:
                        break
            listener.processing_thread = threading.Thread(target=listener.process, daemon=True)
            listener.processing_thread.start()
            log_event("已重新拉起热键分发线程")
        except Exception as e:
            log_event(f"重新拉起热键分发线程失败: {e}")

    def nativeEvent(self, eventType, message):
        """接 Windows 会话通知：解锁/登录后主动重挂全局热键。

        锁屏和解锁那一瞬间，钩子回调会被系统卡住，一旦超过 LowLevelHooksTimeout，
        WH_KEYBOARD_LL 就被摘掉且不给任何通知（见 check_hotkeys_alive）。解锁是个明确信号，
        收到后延迟 1.2 秒（等桌面切回来、钩子线程缓过来）无条件重挂一次。"""
        try:
            if eventType == b"windows_generic_MSG":
                msg = ctypes.cast(int(message), ctypes.POINTER(_MSG)).contents
                if msg.message in (WM_DISPLAYCHANGE, WM_DPICHANGED):
                    # 插拔显示器 / 改分辨率 / 改排列 / 改缩放：窗口八成已经被丢到看不见的地方了。
                    # 等桌面切完（0.9 秒）再摆，那时 Qt 的屏幕表也更新过来了。
                    log_event("显示配置变了（0x%04X），稍后重新摆放窗口" % msg.message)
                    QTimer.singleShot(900, self.guard_window_visible)
                if msg.message == WM_WTSSESSION_CHANGE and msg.wParam == WTS_SESSION_LOCK:
                    # 锁屏那一下按的键（Win+L 里的 Win 和 L）永远收不到松键事件，趁早擦掉，
                    # 免得到解锁时热键已经整套失灵（真凶见 clear_stuck_keys）
                    self.clear_stuck_keys()
                if msg.message == WM_WTSSESSION_CHANGE and msg.wParam in (WTS_SESSION_UNLOCK, WTS_SESSION_LOGON):
                    log_event("检测到解锁/登录，稍后重挂全局热键")
                    QTimer.singleShot(800, lambda: self.recover_hotkeys("解锁/登录后"))
                    # 解锁后静默重启一次（真人要求）：锁屏期间 Windows 会摘掉低级键盘钩子、
                    # 把窗口丢到屏幕外，修补总有漏网的；重启最干净——进度和窗口位置在退出前
                    # 已经钉住，新进程从 config 原样接上，而且起来是**藏着**的。
                    QTimer.singleShot(1200, self.restart_on_unlock)
                    # 解锁时 Windows 可能已经把窗口挪到桌面外（锁屏期间显示器断电/分辨率抖动），
                    # 窗口当时若还开着，顺手拉回它该在的位置；藏着的话等下次 show 自动处理
                    QTimer.singleShot(900, self.ensure_on_screen)
                    QTimer.singleShot(1600, self.guard_window_visible)
        except Exception:
            pass
        return super().nativeEvent(eventType, message)

    def initUI(self):
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)  # 偷瞄模式浮现时不抢焦点；老板键路径仍显式 activateWindow
        self.setMouseTracking(True)

        self.main_layout = QVBoxLayout()
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.content_frame = CornerFrame()
        self.content_layout = QVBoxLayout(self.content_frame)

        # 不再给左右各加 5px 外框留白：那会让左右比上下各多 5px，四边就对不齐了。
        # （圆角是 5px，但页边距本身至少也有几像素，正文不会贴到圆角上）
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(0)

        self.text_edit = ReaderTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setFrameStyle(QFrame.NoFrame)
        self.text_edit.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 要能拖选才能划线；选中不改正文，只用来算Range。焦点策略保持 NoFocus，
        # 免得窗口抢走工作窗口的键盘焦点。
        self.text_edit.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text_edit.setFocusPolicy(Qt.NoFocus)
        # 正文区不是输入框：光标一律箭头（缩放区/拖动时临时换形状）
        self.text_edit.set_pinned_cursor(Qt.ArrowCursor)
        # 右键菜单交给我们自己：划到高亮上给划线菜单，正文上给窗口菜单
        self.text_edit.setContextMenuPolicy(Qt.NoContextMenu)

        self.text_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.text_edit.setMinimumHeight(0)
        self.text_edit.document().setDocumentMargin(0)

        self.text_edit.installEventFilter(self)
        # 视口滚一下就记一次阅读进度（页内滚轮/偷瞄滚轮只动视口，local_start_index 不动）
        self.text_edit.verticalScrollBar().valueChanged.connect(self.record_view_position)
        # 列表页滚到底就续下一页（"页面下滑到底了继续加载"）：不用按 ↓ 把光标挪下去才会加载
        self.text_edit.verticalScrollBar().valueChanged.connect(self.feed_autoload_more)
        # 鼠标事件其实都发给 viewport（上次滚轮那个坑），所以划选/单击必须装在 viewport 上
        self.text_edit.viewport().installEventFilter(self)
        self.text_edit.viewport().setMouseTracking(True)
        # 悬停事件是兜住光标用的：真实鼠标移动时它的处理顺序在最后
        self.text_edit.viewport().setAttribute(Qt.WA_Hover, True)

        self.content_layout.addWidget(self.text_edit)

        # 背诵专用页脚：**只有文字，没有按钮**。真人原话："不用按钮，有有效信息就行"——
        # 评分靠 1-4 键和右键菜单，页脚只要把「还剩多少」和「按下去会变成什么」显示出来：
        #     新 20 · 学 4 · 复 160　今日已 1
        #     1 重来 <1 分　2 困难 <6 分　3 良好 <10 分　4 容易 9 天
        # 折行由 fill_review_bar 自己按字号算（不用 QLabel 的 wordWrap，否则会在
        # "1 重来"和"<1 分"之间断开），所以高度严格等于行数，不留空行、不占固定高度。
        # 平时整条藏着；安全文档盖上来时也藏着——周报底下挂一行评分信息，一眼就露馅。
        self.review_bar = QWidget()
        self.review_bar.setObjectName("reviewBar")
        # 竖向 Maximum：页脚永远只占它需要的那一点高度。默认策略下 QVBoxLayout 会把
        # 多余空间也分给它（实测占了半个窗口高），正文区就被压掉一半。
        self.review_bar.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        bar_layout = QVBoxLayout(self.review_bar)
        bar_layout.setContentsMargins(6, 2, 6, 3)
        bar_layout.setSpacing(0)
        self.review_info_label = QLabel("")
        # 横向 Ignored：窗口窄的时候文字自己收缩，绝不把窗口顶宽（Fixed 策略曾把
        # top-level 的 minimumSizeHint 从 69 顶到 494，进背诵瞬间窗口 429→494）
        self.review_info_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        self.review_info_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.review_info_label.setTextInteractionFlags(Qt.NoTextInteraction)
        bar_layout.addWidget(self.review_info_label)
        self.review_bar.setVisible(False)
        self.content_layout.addWidget(self.review_bar)

        self.main_layout.addWidget(self.content_frame)
        self.setLayout(self.main_layout)

        w = self.config.get("window_width", 400)
        h = self.config.get("window_height", 300)
        self.resize(w, h)
        # 恢复上次关闭时的位置；没存过或位置已不在当前桌面（比如拔了显示器）才回默认
        sx, sy = self.config.get("win_x"), self.config.get("win_y")
        if isinstance(sx, int) and isinstance(sy, int) and self._point_on_desktop(sx, sy):
            self.move(sx, sy)
        else:
            self.move(100, 100)
        self.oldPos = self.pos()

        self.apply_style()

    def update_viewport_cursor(self, event):
        """正文区光标：默认箭头（不是输入框的 I 形）；拖动中/右下角缩放区给对应光标。"""
        if self.filter_drag_origin is not None:
            want = Qt.SizeAllCursor
        elif (event.buttons() == Qt.NoButton
              and self.is_in_resize_area(self.text_edit.viewport().mapTo(self, event.pos()))):
            want = Qt.SizeFDiagCursor
        elif event.buttons() == Qt.NoButton and self.feed_hover_title(event.pos()):
            want = Qt.PointingHandCursor     # 标题能点（知乎回答页 → 该问题的全部回答）
        elif event.buttons() == Qt.NoButton and self.reading_link_at(event.pos()) is not None:
            want = Qt.PointingHandCursor     # 注释标记能点：原文 ↔ 注释
        else:
            want = Qt.ArrowCursor
        self.text_edit.set_pinned_cursor(want)

    def eventFilter(self, source, event):
        if isinstance(source, QDialog):
            handles = set(getattr(self, "_wheel_panel_handles", ()))
            if event.type() == QEvent.Show:
                handles.add(int(source.winId()))
            elif event.type() in (QEvent.Hide, QEvent.DeferredDelete):
                handles.discard(int(source.winId()))
            self._wheel_panel_handles = tuple(handles)
            return super().eventFilter(source, event)
        # 划选 / 单击划线 / 中键拖窗口都在 viewport 上收（滚轮那个坑：事件不发往 text_edit 本身）
        if source is self.text_edit.viewport():
            if event.type() == QEvent.MouseMove:
                self.update_viewport_cursor(event)
            elif event.type() in (QEvent.Leave, QEvent.HoverLeave):
                # 指针离开正文区：形状恢复默认，免得缩放光标被带出去
                self.text_edit.set_pinned_cursor(Qt.ArrowCursor)
            # 偷瞄模式下这些事件照旧往下走：左键已经不会退出偷瞄了，
            # 所以正文区要能正常划选、点击（选区/划线面板都按常规流程处理）。
            if event.type() == QEvent.MouseButtonDblClick and self.peek_mode:
                # 偷瞄时双击正文 = 换成安全文档（窗口继续亮着、偷瞄状态保持，只换内容）
                self.enter_safe_mode()
                return True
            if event.type() == QEvent.MouseButtonDblClick and self.feed_mode:
                # 社区页：双击 = 进去/折叠（列表现在单击就进，双击走 force 直接做动作，
                # 不会被"已经选中"当成第二次单击）
                self.feed_click(event.pos(), force=True)
                self.clear_text_selection()
                return True
            if event.type() == QEvent.MouseButtonPress:
                # 按下这一刻记一下有没有选区：鼠标一按选区就没了，等到 release 再问就问不出来
                self._feed_press_had_sel = bool(self.text_edit.textCursor().hasSelection())
            if event.type() == QEvent.MouseButtonPress and self.on_viewport_press(event):
                return True
            if event.type() == QEvent.MouseMove and self.on_viewport_move(event):
                return True
            if event.type() == QEvent.MouseButtonRelease and self.on_viewport_release(event):
                return True
        # 滚轮：**viewport 和 text_edit 两条路都要接**。Qt 把滚轮发给谁是不一定的
        # （鼠标停在正文上一般落在 viewport，焦点在控件上时可能落在 text_edit），以前只接了
        # text_edit，于是本地书页"有时候滚一行、有时候翻一整页"（真人 2026-10-19 反馈）。
        if (event.type() == QEvent.Wheel
                and (source is self.text_edit or source is self.text_edit.viewport())):
            delta = event.angleDelta().y()
            try:
                pixel_dy = int(event.pixelDelta().y())
            except Exception:
                pixel_dy = 0
            if self.feed_mode:
                # 横着看：触摸板左右滑（dx）和 Shift+滚轮都用来左右滑，
                # 一次走"滚动行数"那么多行的高度；这一页没有横向溢出就照旧上下滚。
                dx = int(event.angleDelta().x())
                if dx:
                    if self._feed_hslide(dx):
                        return True
                elif delta and (event.modifiers() & Qt.ShiftModifier):
                    step = self._feed_hstep()
                    if self._feed_hslide(-step if delta > 0 else step):
                        return True
            if not delta and not pixel_dy:
                return super().eventFilter(source, event)     # 横向滚轮/倾斜轮：不抢
            if self.review_mode or self.feed_mode:
                # 卡片页、社区页：滚它们自己（同样是设置里那几行），不接页、不碰书页进度。
                # **这条要排在"没选书就拦住"前面**：社区页跟书没关系，没选书也得能滚
                # （以前排在后面，没选书时托盘里进社区页滚轮是死的）。
                self._local_wheel_step(delta, pixel_dy)
                return True
            # 现在只剩本地书这一种：没打开书就不滚（空文档算几何会崩）
            if not self.is_local_mode:
                return True

            # 本地书页（到缓冲区边沿自动衔接）和网络书（滚不动才换章）都走这一条，
            # 一格滚多少行由设置决定
            self._local_wheel_step(delta, pixel_dy)
            return True
        return super().eventFilter(source, event)

    def _point_on_desktop(self, x, y):
        """坐标是否还落在某块屏幕上（虚拟桌面并集内），防止换了显示器窗口飞出屏。"""
        union = QRect()
        for scr in QApplication.instance().screens():
            union = union.united(scr.geometry())
        return not union.isNull() and union.contains(x, y)

    def save_window_pos(self):
        """记住窗口当前位置，下次启动原位出现。

        **只记"确实落在某块真实屏幕上"的位置**：锁屏解锁、拔显示器、缩放变化之后，Windows 会把
        窗口丢到桌面之外；这时候照着记下来，就是把一个坏坐标写进配置，下次召唤又按它摆一次、
        再被 ensure_on_screen 挪回来——日志里"窗口被挪到屏幕外，已挪回…"于是每次显示都要重来一遍
        （2026-10-16 实测过这个循环）。宁可不更新，也不存坏坐标。
        """
        try:
            if not window_on_real_screen(int(self.winId())):
                return
            self.config["win_x"] = self.x()
            self.config["win_y"] = self.y()
            self.save_config()
        except Exception:
            pass

    def sync_qt_pos_from_win32(self, hwnd):
        """Win32 挪完窗口后，把 Qt 缓存的坐标改成同一个点。

        Qt 用的是逻辑像素，系统缩放 150%/200% 时和物理像素差一个倍数。不同步的话
        Qt 还揣着旧位置，下一次 show / 样式刷新就把窗口拉回屏幕外——日志里
        "已强制挪回主屏"会在每次显示时重复出现，就是没同步留下的病根。"""
        try:
            rect = window_rect(hwnd)
            if not rect:
                return
            dpr = float(self.devicePixelRatioF()) or 1.0
            self.move(int(round(rect[0] / dpr)), int(round(rect[1] / dpr)))
        except Exception:
            pass

    def _rect_usable(self, rect):
        """这块矩形，人**看得见、够得着**吗？

        判据取"和某块屏幕的工作区有足够的重叠"：宽高各至少露出一半、或至少露出
        `MIN_VISIBLE` 那么多。以前这里问的是 Win32 的 `MonitorFromWindow`——
        窗口刚 show 的那一瞬它经常还答"不在任何屏幕上"，于是每唤出一次就白挪一次，
        用户看到的是"窗口跳了一下/闪一下就跑到别处"。
        """
        if rect is None or rect.width() <= 0 or rect.height() <= 0:
            return False
        need_w = max(1, min(rect.width() // 2, self.MIN_VISIBLE))
        need_h = max(1, min(rect.height() // 2, self.MIN_VISIBLE))
        try:
            screens = QApplication.instance().screens() or []
        except Exception:
            screens = []
        for scr in screens:
            avail = scr.availableGeometry()
            inter = avail.intersected(rect)
            if inter.width() >= need_w and inter.height() >= need_h:
                return True
        return False

    MIN_VISIBLE = 120        # 至少露出这么多像素才算"在屏幕上"

    def ensure_on_screen(self):
        """召唤/浮现后确保窗口在**用户看得见的地方**，看不见才动它。

        锁屏解锁、显示器断电、拔过显示器之后，Windows 会把窗口丢到桌面之外（实测见过
        x = 上次位置 − 一整屏宽）。这里用 Qt 自己的几何判断"看不看得见"，顺序是：
          1. 已经看得见 → 一个像素都不动（这是绝大多数情况，**以前却是每次都挪**）；
          2. 配置里记住的位置（用户自己摆的地方）；
          3. 主屏工作区左上角 +60；
          4. 都不行才退回 Win32 物理兜底，并把 Qt 坐标同步过来。
        前两步都用 Qt 的 `move()`：逻辑像素，多屏 DPI 由 Qt 自己换算。
        """
        try:
            if not self.isVisible():
                return              # 窗口藏着的时候别动它，免得和下一次 show 打架
            geo = self.frameGeometry()
            if geo.width() <= 0 or geo.height() <= 0:
                # 刚 show 的那一瞬几何还没算完。这时候判断一定是"看不见"，挪一次就白挪一次
                # ——日志里"窗口被挪到屏幕外"每次显示都刷一遍，就是这么来的。
                # 等这一轮事件走完再判，最多等两次，免得卡进循环。
                if getattr(self, "_ensure_retries", 0) < 2:
                    self._ensure_retries = getattr(self, "_ensure_retries", 0) + 1
                    QTimer.singleShot(0, self.ensure_on_screen)
                return
            self._ensure_retries = 0
            if self._rect_usable(geo):
                return
            old = (self.x(), self.y())
            candidates = []
            sx, sy = self.config.get("win_x"), self.config.get("win_y")
            if isinstance(sx, int) and isinstance(sy, int) and self._point_on_desktop(sx, sy):
                candidates.append((sx, sy, "上次的位置"))
            try:
                avail = QApplication.primaryScreen().availableGeometry()
                candidates.append((avail.left() + 60, avail.top() + 60, "主屏工作区"))
            except Exception:
                pass
            for x, y, label in candidates:
                # 用算出来的矩形判断，不回头读 frameGeometry：move() 之后它要下一帧才更新
                if self._rect_usable(QRect(x, y, geo.width(), geo.height())):
                    self.move(x, y)
                    log_event("窗口不在可见范围内，已挪回%s (%d,%d)，原来在 (%d,%d)"
                              % (label, x, y, old[0], old[1]))
                    return
            hwnd = int(self.winId())
            if force_window_to_primary(hwnd):
                self.sync_qt_pos_from_win32(hwnd)
                log_event("窗口不在任何真实屏幕上，已用 Win32 挪回主屏并同步 Qt 坐标")
            else:
                log_event("窗口不在任何真实屏幕上，但挪回主屏失败")
        except Exception as e:
            log_event(f"屏幕校验异常: {e}")

    def _window_off_screen(self):
        """窗口现在是不是谁也看不见。返回 (看不清, 依据)。

        两个信号都问，任一为真就算"可能看不见"，但**摆的时候只用 Qt 的坐标**（见
        recover_window_placement）：以前用 Win32 的 SetWindowPos 挪、再把物理像素除以 dpr
        同步回 Qt，两套坐标一打架，窗口就在"屏幕外"和"拉回来"之间来回跳——人看到的就是一闪一闪。

        - Qt 侧：`_rect_usable` 和某块屏幕有足够重叠（和 move/setGeometry 同一套逻辑像素）。
        - Win32 侧：`MonitorFromWindow(MONITOR_DEFAULTTONULL)` 不为 0（它不带 Qt 的缓存，
          拔过显示器 / 改过排列之后，Qt 的屏幕表可能是旧的）。
        """
        try:
            geo = self.frameGeometry()
        except Exception:
            geo = QRect()
        qt_ok = self._rect_usable(geo)
        try:
            win_ok = window_on_real_screen(int(self.winId()))
        except Exception:
            win_ok = True
        if qt_ok and win_ok:
            return (False, "")
        if not qt_ok and not win_ok:
            return (True, "Qt 与 Win32 都说不屏幕上")
        return (True, "Qt 说看不见" if not qt_ok else "Win32 说不屏幕上")

    def recover_window_placement(self, reason=""):
        """把窗口摆回人看得见的地方。**全程只用 Qt 的 setGeometry**，摆完再复核一遍。

        候选位置：记住的位置 → 主屏工作区左上角 +60 → 主屏左上角 +20。摆不好就记一笔并
        安静五分钟，绝不在屏幕上反复试。
        """
        try:
            w = self.width() or int(self.config.get("window_width", 360) or 360)
            h = self.height() or int(self.config.get("window_height", 480) or 480)
            cands = []
            sx, sy = self.config.get("win_x"), self.config.get("win_y")
            if isinstance(sx, int) and isinstance(sy, int):
                cands.append((sx, sy, "记住的位置"))
            try:
                avail = QApplication.primaryScreen().availableGeometry()
                cands.append((avail.left() + 60, avail.top() + 60, "主屏左上角+60"))
                cands.append((avail.left() + 20, avail.top() + 20, "主屏左上角+20"))
            except Exception:
                pass
            for x, y, label in cands:
                if not self._rect_usable(QRect(x, y, w, h)):
                    continue
                self.setGeometry(QRect(x, y, w, h))
                try:
                    self.config["win_x"], self.config["win_y"] = x, y
                    self.save_config()
                except Exception:
                    pass
                self._place_cooldown_until = time.time() + 30.0
                self._place_fail_streak = 0
                log_event("窗口搬到%s (%d,%d)%s" % (label, x, y, ("：" + reason) if reason else ""))
                # Qt 的 move 要下一轮事件循环才真的落到窗口上，所以别当场判死：260 毫秒后复核
                QTimer.singleShot(260, self._verify_placement)
                return True
            self._place_fail_streak += 1
            self._place_cooldown_until = time.time() + 300.0
            log_event("没有可用的摆放位置（Qt 屏幕表 %s），改用 Win32"
                      % [str(sc.geometry()) for sc in (QApplication.instance().screens() or [])])
            self._win32_last_resort()
        except Exception as e:
            log_event(f"摆窗口异常: {e}")
        return False

    def _verify_placement(self):
        """摆完 260 毫秒复核一次：真在屏幕上就收工，还在外面就用 Win32 兜一次然后安静五分钟。"""
        try:
            hwnd = int(self.winId())
            if self._rect_usable(self.frameGeometry()) and window_on_real_screen(hwnd):
                return
            log_event("摆完复核仍看不清（Qt %s，Win32 %s），改用 Win32 兜底"
                      % (self.frameGeometry(), window_rect(hwnd)))
            self._win32_last_resort()
            self._place_cooldown_until = time.time() + 300.0
        except Exception as e:
            log_event(f"摆放复核异常: {e}")

    def _win32_last_resort(self):
        """Qt 摆不动的时候用 Win32 硬挪一次（多半是 Qt 的屏幕表过期）。

        只在摆放失败时走这一条，走完安静五分钟——以前正是"每 5 秒挪一次、每次都被判回来"
        那个循环，把窗口抽成了一闪一闪的。
        """
        try:
            hwnd = int(self.winId())
            if not force_window_to_primary(hwnd):
                log_event("Win32 也没挪动")
                return False
            self.sync_qt_pos_from_win32(hwnd)
            self.save_window_pos()
            log_event("Win32 挪到主屏：%s" % (window_rect(hwnd),))
            return True
        except Exception as e:
            log_event(f"Win32 兜底失败: {e}")
            return False

    def guard_window_visible(self):
        """定时复核：窗口看着可见、其实不在任何屏幕上，就摆回来。

        只在**已经露脸超过一秒**（`_shown_at`）之后才判——刚 show 那一瞬 Win32 常答"不在任何
        屏幕上"，那时动它就是每次唤出都白挪一下。摆完有 30 秒冷却、连续两次摆不好就安静五分钟，
        所以最坏情况下人也只会看到窗口跳一次，不会来回闪。
        """
        try:
            if not self.isVisible():
                return
            if time.time() - getattr(self, "_shown_at", 0.0) < 1.0:
                return
            if time.time() < getattr(self, "_place_cooldown_until", 0.0):
                return
            bad, why = self._window_off_screen()
            if bad:
                self.recover_window_placement(why)
        except Exception as e:
            log_event(f"屏幕复核异常: {e}")

    def initTray(self):
        self.tray_icon = QSystemTrayIcon(self)
        # 极简图标：一枚白色书签（圆角条 + 底部三角缺口），透明底，别再放字和色块
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(245, 245, 245))
        path = QPainterPath()
        path.addRoundedRect(21, 6, 22, 52, 5, 5)
        notch = QPainterPath()
        notch.moveTo(27, 58)
        notch.lineTo(32, 44)
        notch.lineTo(37, 58)
        notch.closeSubpath()
        painter.drawPath(path.subtracted(notch))
        painter.end()
        self.tray_icon.setIcon(QIcon(pixmap))
        self.tray_icon.setToolTip("StealthReader 阅读器（进程运行中）")
        tray_menu = QMenu()
        tray_menu.addAction("显示/隐藏（老板键）").triggered.connect(
            lambda _checked=False: self.toggle_window("tray"))
        tray_menu.addAction("隐形背诵（Anki 卡片）").triggered.connect(self.toggle_review_mode)
        tray_menu.addAction("社区统一流（知乎/V2EX…）").triggered.connect(self.toggle_feed_mode)
        tray_menu.addAction("叫回 Anki 窗口").triggered.connect(self.rescue_anki_window)
        tray_menu.addAction("本地书架…").triggered.connect(self.open_local_shelf)
        tray_menu.addAction("打开本地书籍…").triggered.connect(self.open_local_file_dialog)
        tray_menu.addAction("设置…").triggered.connect(self.open_settings)
        tray_menu.addAction("云端同步…").triggered.connect(self.open_sync_dialog)
        tray_menu.addSeparator()
        tray_menu.addAction("重新启动").triggered.connect(self.restart_app)
        tray_menu.addAction("退出").triggered.connect(self.quit_app)
        modernize_menu(tray_menu)
        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self.on_tray_activated)
        self.tray_icon.show()
        # 图标出现在任务栏角溢出区（^）里，右键任务栏 → 任务栏设置 → 任务栏角溢出，
        # 把 StealthReader 打开就能常驻右下角

    def on_tray_activated(self, reason):
        # 单击就切换显隐，双击太绕
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.toggle_window("tray")

    # 刚唤出的这一小段里，任何"收起"都当成重复触发忽略掉。
    # 真人再快也不会 0.45 秒内按两下；而"唤出后没抢到前台"时，系统/别的软件可能立刻替它
    # 把窗口收走，用户看到的就是"闪一下就没了"。忽略的代价只是"再按一次"，
    # 反过来（窗口自己吞掉唤出）就没法用了。
    WAKE_GRACE = 0.45

    def showEvent(self, event):
        """窗口每次露脸都记一笔时间——`toggle_window` 靠它认出"刚唤出的那一下"。

        写在 `showEvent` 里，而不是只写在老板键那条分支上：启动、托盘、偷瞄，以及以后
        新加的任何显示路径都要经过这里，一处就覆盖全了。（以前只有老板键那条记，
        于是"启动后立刻按老板键"那一下完全不受临界期保护。）
        """
        self._shown_at = time.time()
        super().showEvent(event)

    def poll_wake_event(self):
        """启动器敲了一下：把窗口亮出来（不是切换——亮着就只把它提到前面）。"""
        h = getattr(self, "_wake_event", None)
        if not h:
            return
        try:
            r = ctypes.windll.kernel32.WaitForSingleObject(h, 0)
        except Exception:
            return
        if r != 0:                     # 0 = WAIT_OBJECT_0，其余都是"没敲"
            return
        log_event("启动器叫醒：把窗口亮出来（之前可见=%s）" % bool(self.isVisible()))
        self.wake_window("启动器")

    def wake_window(self, source="启动器"):
        """把窗口实打实摆到屏幕上并拿到焦点；**不**因为"它以为自己是可见的"就反手收起。"""
        if self.peek_mode:
            # 偷瞄的那套输入钩子会把这之后的点击判成"要退出"，先收干净
            self._drop_peek_state()
        self.showNormal()
        self._shown_at = time.time()
        self.apply_style()
        self.raise_()
        self.activateWindow()
        self.ensure_on_screen()
        QTimer.singleShot(1200, self.guard_window_visible)   # 露脸一秒后复核位置
        if self.config.get("auto_mode", False):
            self.chameleon_timer.start()
            self.adjust_color_to_background()
        if self.config.get("antishot_mode", False):
            set_window_protection(int(self.winId()), True)

    def toggle_window(self, source="boss"):
        current_time = time.time()
        if current_time - self.last_toggle_time < 0.3:
            return
        if self.isVisible():
            shown_for = current_time - getattr(self, "_shown_at", 0.0)
            if shown_for < self.WAKE_GRACE:
                # 2026-10-19 实测日志：解锁后一口气出现"触发→隐藏、触发→显示、触发→隐藏"，
                # 每次显示都紧跟一次收起，界面上的观感就是"按唤醒、闪一下、没了"。
                # 这一下不认，让它留在屏幕上。
                log_event("忽略一次收起（%.0fms 前刚唤出，来源 %s）"
                          % (shown_for * 1000, source))
                return
        self.last_toggle_time = current_time

        if self.isVisible():
            log_event("老板键 -> 隐藏窗口（来源 %s）" % source)
            if self.peek_mode:
                # 偷瞄状态里被收起来：钩子先卸掉，否则下次唤出后"随便点一下"就被判成
                # 退出偷瞄，窗口刚露脸又被收走（日志里 14:14:12 就是这么一闪的）。
                self._drop_peek_state()
            self.dismiss_action_panel(cancelled=True)   # 连同待确认的划选一起作废
            if self.is_local_mode and not self._book_veiled():
                # 收起来 = "先看到这儿"：记视口顶那一行，而不是本页页首（页内滚过会差一屏）
                self.config["last_local_pos"] = self.current_top_offset()
            self.save_window_pos()
            self.hide()
        else:
            log_event("老板键 -> 显示窗口（来源 %s）" % source)
            self.wake_window(source)

    # --- 偷瞄模式：Ctrl+E 浮现，滚轮在任何地方都能翻页，其他输入一律退出 ---
    def toggle_peek(self):
        """偷瞄键：**只动可见层，绝不换页**。

        当前是哪一页（书页 / 卡片页 / 安全文档页）就浮现哪一页——和老板键一样，
        可见层与内容层正交。以前这里会把背诵/安全文档先退掉（"偷瞄的永远是书"），
        在卡片页按一下偷瞄键就得重新进牌组，会话、计数、撤销上下文全丢，是错的。
        """
        now = time.time()
        if now - self.peek_last_toggle < 0.3:
            return
        self.peek_last_toggle = now
        if self.peek_mode:
            self.exit_peek("peek_key")
            return
        if now - self.peek_last_exit < 0.35:
            return  # 刚退出的那一下按键余波，别当成新指令再进去
        self.enter_peek()

    def refresh_peek_rect(self):
        """记下窗口当前在屏幕上的物理像素矩形；钩子线程只拿它做一次坐标比较。"""
        try:
            hwnd = int(self.winId())
        except Exception:
            hwnd = 0
        rect = window_rect(hwnd) if hwnd else None
        if rect is None:
            g = self.frameGeometry()
            rect = (g.left(), g.top(), g.left() + g.width(), g.top() + g.height())
        self.peek_window_rect = tuple(int(v) for v in rect)

    @staticmethod
    def screens_physical():
        """[(物理像素矩形, 缩放比), ...]。

        Qt 的 `QScreen.geometry()` 是逻辑像素，乘上 dpr 才是 Windows / 钩子说的
        物理像素——两边混用就是"菜单跑到右下角"的根源。
        """
        out = []
        for screen in (QApplication.screens() or []):
            try:
                dpr = float(screen.devicePixelRatio() or 1.0)
            except Exception:
                dpr = 1.0
            g = screen.geometry()
            out.append(((g.x(), g.y(), int(round(g.width() * dpr)),
                         int(round(g.height() * dpr))), dpr or 1.0))
        return out

    @staticmethod
    def physical_to_logical(x, y, screens=None):
        """物理像素 → Qt 逻辑像素：落在哪块屏上就按那块屏的缩放比除。"""
        sc = screens if screens is not None else StealthReader.screens_physical()
        dpr = None
        for (gx, gy, gw, gh), sdpr in sc:
            if gx <= x < gx + gw and gy <= y < gy + gh:
                dpr = sdpr
                break
        if dpr is None:
            dpr = sc[0][1] if sc else 1.0          # 不在任何屏上：按主屏算
        if not dpr or dpr <= 0:
            dpr = 1.0
        return QPoint(int(round(x / dpr)), int(round(y / dpr)))

    def peek_point_inside(self, x, y):
        """这一点是不是落在自己窗口里（钩子线程也能调：只读一个元组，不碰 Qt 对象）。"""
        rect = getattr(self, "peek_window_rect", None)
        if not rect:
            return False
        left, top, right, bottom = rect
        return left <= int(x) < right and top <= int(y) < bottom

    def peek_wheel_over_panel(self, x, y):
        """钩子只查 Win32 命中窗口；统计/目录面板上的滚轮归它们自身。"""
        handles = getattr(self, "_wheel_panel_handles", ())
        if not handles:
            return False
        try:
            api = _tb_api()
            hit = api.WindowFromPoint(_POINT(int(x), int(y)))
            root = api.GetAncestor(ctypes.c_void_p(hit), 2) if hit else 0
            return int(root or 0) in handles
        except Exception:
            return False

    def show_peek_menu(self, x, y):
        """偷瞄里在窗口上按右键：弹右键菜单，**不退出偷瞄**。

        `x, y` 是低级鼠标钩子给的**物理像素**（这台机器 3840×2160），而 Qt 的窗口
        坐标是去掉了缩放的**逻辑像素**（1920×1080，dpr=2）。以前直接拿物理坐标去
        `exec_`，点明明在窗口里，菜单却被判成"在屏幕外"，被夹到屏幕右下角。
        """
        if not self.peek_mode:
            return
        self.peek_menu_open = True
        try:
            cmenu = self.build_context_menu()
            modernize_menu(cmenu)
            cmenu.exec_(self.physical_to_logical(int(x), int(y)))
            cmenu.deleteLater()
        finally:
            self.peek_menu_open = False
            self.refresh_peek_rect()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.refresh_peek_rect()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_peek_rect()

    def enter_peek(self):
        """浮现但不抢焦点，挂全局滚轮。挂不上钩子就不进——半吊子的偷瞄只会让人困惑。

        不碰内容层：屏幕上是哪一页就浮现哪一页（卡片页 = 那张卡、安全文档页 = 那份文档）。"""
        if self.peek_mode:
            return
        self.peek_wheel_captured = True   # 重新进偷瞄：滚轮默认归我们（上次的暂放不带到这回）
        if not self.peek_input_hook.install(self.config.get("peek_key", "ctrl+e")):
            print("偷瞄模式未启动：全局输入钩子安装失败")
            return
        self.dismiss_action_panel(cancelled=True)   # 进偷瞄时收掉已经在的面板
        self.peek_was_visible = self.isVisible()
        self.peek_mode = True
        self.refresh_peek_rect()        # 窗口内右键要先知道窗口在哪
        self.text_edit.set_pinned_cursor(Qt.ArrowCursor)   # 模式切换后光标形状回到默认
        if not self.isVisible():
            self.show()  # WA_ShowWithoutActivating：不夺走工作窗口的焦点
        self.raise_()
        self.apply_style()
        self.ensure_on_screen()
        if self.config.get("auto_mode", False):
            self.chameleon_timer.start()
            self.adjust_color_to_background()
        if self.config.get("antishot_mode", False):
            set_window_protection(int(self.winId()), True)

    def _drop_peek_state(self):
        """从偷瞄状态里退出，但**不动可见层**（收起来还是留着，由调用方决定）。

        偷瞄的输入钩子是这样一条规矩：屏幕上出现"别的输入"就当用户要走，立刻收窗口。
        所以一旦有人在偷瞄状态里用老板键/托盘接管了可见层，钩子必须一起卸掉——
        否则窗口刚露脸，紧跟着来的一下点击就被判成"退出偷瞄"，窗口当场没了。
        """
        if not self.peek_mode:
            return
        self.close_peek_panel()          # 面板是偷瞄浮层的一部分：偷瞄收起时一起收
        self.peek_wheel_captured = True
        self.peek_mode = False
        self.peek_last_exit = time.time()
        try:
            self.peek_input_hook.uninstall()
        except Exception:
            pass
        try:
            self.text_edit.set_pinned_cursor(Qt.ArrowCursor)
        except Exception:
            pass

    def exit_peek(self, reason=""):
        """退出偷瞄 = **把窗口收起来**（等价于老板键的隐藏），内容层一个字都不动。

        退出去时屏幕上是哪一页，回来还是哪一页：卡片页仍是那张卡（会话/计数/撤销都在），
        安全文档页仍是那份文档。要再叫出来：Ctrl+E 继续偷瞄，或点托盘图标
        （窗口藏起来时不可能是前台窗口，所以老板键那会儿按不了）。"""
        if not self.peek_mode:
            return
        self._drop_peek_state()
        self.apply_style()                # 先恢复正常样式，免得偷瞄那套样式留到下次露脸
        self.hide()
        log_event(f"偷瞄退出（{reason or '未说明'}）→ 窗口已隐藏")

    def on_peek_wheel(self, delta):
        """偷瞄模式的滚轮 = 窗口内的手感：一格还是设置里那几行，到边沿才衔接前后页。

        卡片页/社区页也只滚自己（它们的 local_* 是空壳，一个字都不许碰）。"""
        self._local_wheel_step(delta)

    def _line_height_px(self):
        """光标那一行的高度（只在量不出版面时兜底；正路是 `_line_unit_px`）。"""
        try:
            h = int(round(self.text_edit.cursorRect(self.text_edit.textCursor()).height()))
        except Exception:
            h = 0
        if 6 <= h <= 400:
            return h
        return max(6, int(self.text_edit.fontMetrics().height()))

    def _line_unit_px(self):
        """一行字在**当前版面**上到底多少像素：从视口顶端往下量 3 行再除。

        以前拿"光标那一行"的高度当行高：光标停在标题、空行或者大字号的行上时数就变了，
        拉伸窗口重排之后同一个设置滚出来的距离也不一样（真人："拉伸页面后滚动行为好像又变了"）。
        从视口顶端量、按排版实测，拉窗、换字号、光标在哪都不影响"滚 2 行 = 2 行"。
        """
        te = self.text_edit
        for n in (3, 2, 1):
            try:
                cur0 = te.cursorForPosition(QPoint(2, 1))
                cur1 = QTextCursor(cur0)
                cur1.movePosition(QTextCursor.Down, QTextCursor.MoveAnchor, n)
                span = te.cursorRect(cur1).top() - te.cursorRect(cur0).top()
            except Exception:
                span = 0
            if span >= 6:
                unit = float(span) / n
                if 8.0 <= unit <= 80.0:
                    return unit
        return float(max(8, self._line_height_px()))

    def _lines_to_px(self, n):
        """n 行（可以是小数）= 多少像素。滚轮和方向键都只走这一条，行为才一致。"""
        try:
            n = float(n)
        except Exception:
            return 0
        if not n:
            return 0
        return int(round(n * self._line_unit_px()))

    LOCAL_PAGE_CHARS = 5000

    def _local_scroll_seamless(self, px):
        """长文本按像素滚，边沿处把前/后一段**接上**，视线上不跳。

        往下到底：下一段的第 0 行 = 刚才视口的第一行，所以滚动条归 0 就是续着看；
        往上到顶：先把更早的一段渲染出来，再把"原来视口第一行"摆回屏幕顶端（用它的
        cursorRect 定位，不靠猜），然后把剩下的像素继续滚——于是"往上一点"真的只
        往上一点，不会忽然退到一整屏之前，也不会翻章。
        """
        te = self.text_edit
        guard = 0
        while px and guard < 12:
            guard += 1
            sb = te.verticalScrollBar()
            before = sb.value()
            sb.setValue(int(round(before + px)))
            px -= sb.value() - before
            if not px:
                break
            sb = te.verticalScrollBar()
            if px > 0 and sb.maximum() > 0 and sb.value() >= sb.maximum():
                # 到底：接下一段（新缓冲第 0 行就是刚才视口第一行，视线无缝）
                cursor = te.cursorForPosition(QPoint(0, 0))
                new_start = min(self.local_start_index + cursor.position(),
                                max(0, len(self.local_full_text) - 1))
                if new_start <= self.local_start_index:
                    break                       # 已经是全文最后一屏
                self.local_page_history.append(self.local_start_index)
                self.local_start_index = new_start
                self.render_local_page()
                self._save_local_pos()
                continue
            if px < 0 and sb.maximum() > 0 and sb.value() <= 0:
                # 到顶：接上一段，并让"原来视口第一行"还停在屏幕顶端。
                # 只往前挪**半屏**：窗口是固定 5000 字，挪满 5000 的话那一行正好落在窗口
                # 末尾，再想把它摆回顶端就没下文可垫（会被滚到底钳住），视线就还是跳。
                if self.local_start_index <= 0:
                    break                       # 已经是全文开头
                anchor = self.local_start_index        # 旧视口第一行对应的全文位置
                new_start = max(0, anchor - self.LOCAL_PAGE_CHARS // 2)
                self.local_start_index = new_start
                self.render_local_page()
                sb = te.verticalScrollBar()
                cur = QTextCursor(te.document())
                cur.setPosition(max(0, min(anchor - new_start,
                                           max(0, len(te.toPlainText()) - 1))))
                # cursorRect 是视口坐标：加上当前滚动量才是"要把这一行顶到屏幕顶端"的值
                y_doc = te.cursorRect(cur).top() + sb.value()
                sb.setValue(max(0, int(round(y_doc))))
                # 缓冲区是"往回续"的，翻页历史已经对不上（PageUp 会几何重算，够用）
                del self.local_page_history[:]
                self._save_local_pos()
                continue
            break

    def _save_local_pos(self):
        """缓冲区换了位置才存档（每个滚轮刻度都写盘太浪费；安全文档/背诵模式不存）。"""
        if self._book_veiled():
            return
        self.config["last_local_pos"] = self.local_start_index
        self.save_config()

    def scroll_px(self, px, flip=True):
        """按像素滚正文——滚轮和方向键共用这一条，滚多少行由设置决定。

        滚到边时**接上下文而不是翻一整页**（真人："滚轮向上到顶应该把上一页渲染出来然后
        继续向上滚动，无缝无感知"）：本地长文本往上到顶就先渲染更早的一段、把原来屏幕上
        第一行摆回原处，剩下那点像素继续滚；往下到底则从"当前视口第一行"接下一段。

        `flip=False`（滚轮 / 上下方向键）只禁掉**换章**（网络书那种整章跳转），
        接上下文照接——那才是无缝。真人："向上滚动还是会变成翻了一整页，这个永远不出现。"
        翻整章/整页仍然只留给明确的翻页键（空格 / PageUp / PageDown）。"""
        if not px:
            return
        if self.feed_mode or (self.review_mode and not self.safe_mode):
            # 社区/卡片：滚它们自己，不接页、不碰书页进度
            sb = self.text_edit.verticalScrollBar()
            sb.setValue(int(round(sb.value() + px)))
            return
        if self.is_local_mode and self.local_full_text:
            # 书页整段交给衔接逻辑（**连"先滚一下"也在里面**：以前这里先滚一次、
            # 里面又滚一次，于是"设 2 行滚了 4 行"）
            self._local_scroll_seamless(px)
            return
        sb = self.text_edit.verticalScrollBar()
        before = sb.value()
        sb.setValue(int(round(before + px)))

    def _local_wheel_step(self, delta, pixel_dy=0):
        """滚轮一格（120）= 设置里的行数，和方向键、偷瞄同一套手感。

        以前本地书页的滚轮交给 Qt 默认（固定约 3 行），方向键却整页翻；
        现在两边都走 `scroll_px`、都按 `_lines_to_px` 算，行数在设置里一起调。

        只有像素的那种滚轮（触摸板/高精度滚轮，`pixelDelta` 有值、`angleDelta` 是 0）
        以前**按像素滚**，于是"窗口里一格 = 系统给的 3 行、偷瞄里一格 = 设置里那几行"，
        同一个手势两处走得不一样（真人 2026-11-09："ce 和 cs 的鼠标滚动行数不一样"）。
        现在这条路也折成**行**：攒够一行才走一行，一次最多走 `lines` 行，
        余数留到下一次——和偷瞄那条路同一个单位。"""
        self.note_reading_activity()      # 滚轮 = 人在读（统计用）
        lines = clamp_config_int(self.config, "arrow_scroll_lines",
                                 ARROW_SCROLL_LINES, 1, ARROW_SCROLL_MAX)
        px = self._lines_to_px(lines)
        try:
            pixel_dy = int(pixel_dy or 0)
        except Exception:
            pixel_dy = 0
        if pixel_dy and not delta:
            if not getattr(self, "_wheel_pixel_path_noted", False):
                self._wheel_pixel_path_noted = True
                log_event("滚轮走的是像素路（pixel=%s）：已按行折算，和偷瞄一致"
                          % pixel_dy)
            unit = max(1, int(round(self._line_unit_px())))
            acc = int(getattr(self, "_wheel_px_acc", 0) or 0) + pixel_dy
            whole = int(acc / unit) if unit else 0
            whole = max(-lines, min(lines, whole))      # 一次最多一个格子的行数
            self._wheel_px_acc = max(-unit * lines, min(unit * lines, acc - whole * unit))
            if whole:
                self.scroll_px(-whole * px, flip=False)
            return
        # **一格只认一次**：同一个物理格子有可能被拆成两拍送进角度路（Qt 把 240 拆成两个 120、
        # 或者同一个事件被两处过滤器各接一次），两拍之间只隔零点几毫秒——"一格两行"就是这么来的，
        # 而偷瞄那边一次钩子消息就是一格，于是差一倍（真人 2026-11-09："cq 还是两行，ce 还是一行"）。
        # 25ms 内的第二拍直接丢掉；人手再快也到不了 40 格/秒，快滚仍然是事件密度说了算。
        # 像素路（触摸板）不吃这一条：它本来就该按收到的像素一点点折成行。
        _now = time.monotonic()
        _gap_ms = (_now - float(getattr(self, "_wheel_last_t", 0.0))) * 1000.0
        _d = int(delta or 0)
        # 必须**同向同量**才算同一格：反向（往上、往下各一格连着来）本来就该各滚各的
        _dup = _gap_ms < 15.0 and _d == int(getattr(self, "_wheel_last_d", 0) or 0)          # 同一个 delta 紧跟着又来一发 = 同一格
        if _dup:
            return
        self._wheel_last_t = _now
        self._wheel_last_d = _d
        notches = min(1.0, abs(float(delta)) / 120.0)
        if notches <= 0:
            return
        self.scroll_px((-1 if delta > 0 else 1) * int(round(px * notches)), flip=False)

    def _feed_hstep(self):
        """左右滑一格走多少像素：和竖直同一套——"滚动行数 × 一行高"。"""
        lines = clamp_config_int(self.config, "arrow_scroll_lines",
                                 ARROW_SCROLL_LINES, 1, ARROW_SCROLL_MAX)
        return max(8, self._lines_to_px(lines))

    def _feed_hslide(self, step):
        """列多的表（技术统计 17 列）靠左右滑看右边的列。

        **横条不显示**（真人："左右滑不要显示进度条"）：`ScrollBarAlwaysOff`，但范围还在，
        `setValue` 照样有效——所以靠滚轮和左右箭头滑，没有那根可以拖的条。
        Qt 富文本的滚动是整页一个，不会只滑一张表。"""
        if not step:
            return False
        try:
            hbar = self.text_edit.horizontalScrollBar()
            # 页边距会让文档比视口宽几像素（行程是个位数），那不是"能横着滑"：
            # 这种假溢出不抢滚轮、也不抢左右键。
            if hbar.maximum() <= 16:
                return False
            hbar.setValue(max(hbar.minimum(),
                              min(hbar.maximum(), hbar.value() + int(step))))
            return True
        except Exception:
            return False

    def on_peek_exit(self, reason):
        self.exit_peek(reason)

    # --- 安全文档模式：一键把书页换成一份预置的工作文档（有人凑过来看屏幕时用） ---
    def safe_doc_text(self):
        """安全文档正文：设置里指了文件就优先用文件，读不出来一律回落内置版——绝不能露出书页。"""
        path = (self.config.get("safe_doc_path") or "").strip()
        if path:
            try:
                if not os.path.exists(path):
                    raise FileNotFoundError(path)
                if path.lower().endswith(".epub"):
                    content, _chapters, _headings, _links = load_epub_with_headings(path)
                else:
                    try:
                        with open(path, "r", encoding="utf-8-sig") as f:
                            content = f.read()
                    except UnicodeDecodeError:
                        with open(path, "r", encoding="gb18030") as f:
                            content = f.read()
                if content and content.strip():
                    return content
                log_event(f"安全文档内容为空，改用内置版: {path}")
            except Exception as e:
                log_event(f"安全文档读取失败({e})，改用内置版: {path}")
        return SAFE_DOC_TEXT

    def update_tray_tooltip(self):
        try:
            if not hasattr(self, "tray_icon"):
                return
            if self.review_mode:
                # 托盘提示里**不放牌组名**：那些名字（背诵::诗句…）本身就是破绽
                s = self.review_session or {}
                tail = ""
                if s.get("remaining") is not None:
                    tail = f" · 待复习 {s['remaining']}"
                self.tray_icon.setToolTip(f"StealthReader（进程运行中）{tail}")
            else:
                self.tray_icon.setToolTip("StealthReader（安全文档模式 · 进程运行中）" if self.safe_mode
                                          else "StealthReader 阅读器（进程运行中）")
        except Exception:
            pass

    def toggle_safe_mode(self):
        if self.safe_mode:
            self.exit_safe_mode()
        else:
            self.enter_safe_mode()

    def _reset_page_layout(self):
        """把"上一屏留下的排版遗留"清干净：滚动位置、视口留白、页底裁切量。

        为什么必须有这一步：页底裁切量（`page_content_bottom` / 视口下留白）是**按视口算出来的**，
        而算的时候还会读当前的 `viewportMargins().bottom()`——社区页留的是它自己那一套
        （实测 19px），于是书页回来重算时会走另一条分支：退出前页底裁切 = 659px、留白 24px，
        退出后变成 631px、留白 32px，**每进出一次都变一点**，人看到的就是
        "进出社区页之后，阅读的字体和大小被动了"。归零再算就没有这个回路。
        """
        try:
            self.text_edit.verticalScrollBar().setValue(0)
            vm = self.text_edit.viewportMargins()
            if vm.left() or vm.top() or vm.right() or vm.bottom():
                self.text_edit.setViewportMargins(0, 0, 0, 0)
            self.page_content_bottom = self.text_edit.viewport().height()
        except Exception:
            pass

    def snapshot_book_state(self):
        """记下"书现在读到哪儿、正文区显示的是什么"。安全文档与隐形背诵共用这一套。"""
        return {
            "is_local_mode": self.is_local_mode,
            "local_file_path": self.local_file_path,
            "local_full_text": self.local_full_text,          # 字符串引用，不复制，不占内存
            "local_start_index": self.local_start_index,
            # 页内滚到哪一行也要存：只存页首的话，回来会掉回本页最上面（看着就是"上翻"）
            "local_top_offset": self.current_top_offset(),
            "local_page_history": list(self.local_page_history),
            "local_chapters": self.local_chapters,
            "local_heading_offsets": self.local_heading_offsets,
            "display_text": self.text_edit.toPlainText(),
        }

    def _settle_page_layout(self):
        """等一轮事件循环再钉一次页底。滚动条出现/消失会改变视口宽度，页底裁切量要按新几何重算；
        社区页/卡片页显示时不动——那两页不用书页那套"退到最后一个完整行"的裁切。

        顺带再钉一次字体：这条计时器跑在"退出社区页/安全文档/背诵"之后的那一轮事件循环里，
        是**最后一双会重排书页的手**。谁在这之前把字体换了，这里都会按配置纠正回来。"""
        if self.feed_mode or (self.review_mode and not self.safe_mode):
            return
        self._pin_book_font("页底定稿")
        self.apply_page_margins()

    def restore_book_state(self, snap, write_progress=True):
        """按快照把书页放回来。

        `write_progress=False` 时一个字节都不许写：隐形背诵退出时正文区还是卡片，
        按几何算出来的"锚点"属于卡片，写进 last_local_pos 就把真书的阅读进度改坏了
        （安全文档那条路要写，因为它恢复的就是书自己的位置）。"""
        if not snap:
            return
        # 先从"上一屏"的排版里出来：不清这一层，页底裁切量会一路漂（见 _reset_page_layout）
        self._reset_page_layout()
        if snap.get("is_local_mode") and snap.get("local_full_text"):
            # 直接把快照里的全文和偏移放回去重渲：位置精确到字，也不用重读文件
            self.is_local_mode = True
            self.local_file_path = snap.get("local_file_path", "")
            self.local_full_text = snap.get("local_full_text", "")
            self.local_start_index = int(snap.get("local_start_index", 0))
            self.local_page_history = list(snap.get("local_page_history", []))
            self.local_chapters = snap.get("local_chapters", [])
            self.local_heading_offsets = snap.get("local_heading_offsets", set())
            self.apply_style()   # 只刷样式：此刻正文区还是上一份内容，锚点会被安全阀挡住，不会改进度
            # 视线也回到原处：页首直接放在"快照里视口顶那一行"，页内滚动一并还原。
            # 进度只跟着**书自己的**这一行走；别的文档的坐标（0 之类）绝不写进来。
            self.local_start_index = max(0, min(int(snap.get("local_top_offset", self.local_start_index)),
                                                len(self.local_full_text) - 1))
            self.render_local_page()
            if write_progress:
                self.config["last_local_pos"] = self.local_start_index
        else:
            self.is_local_mode = False
            self.displaying_local_text = False
            self.local_full_text = ""
            self.local_start_index = 0
            self.apply_style()
            self.set_display_text(snap.get("display_text", "") or "")
        # 几何定稿后再钉一次页底（滚动条的有无会改视口宽度）
        QTimer.singleShot(0, self._settle_page_layout)

    def enter_safe_mode(self):
        """切到安全文档：排版沿用当前设置（同一条渲染管线），窗口位置大小不动，
        划线高亮全部藏起来，书的状态先存快照——退出后原位恢复。"""
        if self.safe_mode:
            return
        if self.feed_mode:
            self.exit_feed_mode(reason="safe")   # 三个内容页互斥：先进社区页的先把书还原回来
        if self.review_mode:
            # 从背诵里切过来：**不能拍书的快照**——此刻正文区是卡片，拍下来的是卡片的坐标，
            # 退出安全文档时会拿它去恢复书页，把书的位置弄坏。只记一个"我是从卡片来的"。
            self.safe_snapshot = {"from_review": True}
            self.dismiss_action_panel(cancelled=True)
            self.safe_mode = True
            self.local_full_text = self.safe_doc_text()
            self.local_start_index = 0
            self.local_page_history = []
            self.local_chapters = []
            self.local_heading_offsets = detect_txt_headings(self.local_full_text)
            self.displaying_local_text = True
            self.ghost_veiled = False
            self.apply_style()
            self.render_local_page()
            self.update_tray_tooltip()
            log_event("安全文档模式：已进入（从背诵切过来，卡片先收着）")
            return
        self.safe_snapshot = self.snapshot_book_state()
        self.dismiss_action_panel(cancelled=True)
        self.safe_mode = True
        # 借用本地渲染管线：字体/字号/行距/段间距/页边距/缩进全都沿用，排版和书页一模一样
        self.is_local_mode = True
        self.local_file_path = ""            # 不指向任何书：不存进度、不挂划线
        self.local_full_text = self.safe_doc_text()
        self.local_start_index = 0
        self.local_page_history = []
        self.local_chapters = []
        self.local_heading_offsets = detect_txt_headings(self.local_full_text)
        self.displaying_local_text = True
        self.ghost_veiled = False
        self.apply_style()                   # 先刷样式：别让文字停在上一状态的透明态
        self.render_local_page()
        self.update_tray_tooltip()
        log_event("安全文档模式：已切换（书页已隐藏，排版保持不变）")

    def exit_safe_mode(self):
        if not self.safe_mode:
            return
        self.safe_mode = False
        snap = self.safe_snapshot or {}
        self.safe_snapshot = None
        if snap.get("from_review"):
            # 进来时是从背诵切的：退出去要回到**那张卡**，而不是书（书的快照还在 review_snapshot 里）
            self.restore_review_view()
        else:
            self.restore_book_state(snap, write_progress=True)
        self.update_tray_tooltip()
        log_event("安全文档模式：已退出（内容已恢复）")

    def restore_review_view(self):
        """把正文区换回那张卡（背诵状态一直没动过，重渲即可）。"""
        self.is_local_mode = True
        self.local_file_path = ""
        self.local_full_text = ""          # 仍然不是书：守卫照旧生效
        self.displaying_local_text = True
        self.apply_style()                 # review_mode 还是 True → 会重渲当前卡
        self.review_timer.start()

    # ================= 隐形背诵模式（Anki 卡片当成一份文档） =================

    def _book_veiled(self):
        """正文区此刻显示的是不是"不是书"的东西（安全文档 / Anki 卡片）。

        划线、书签、阅读进度、导出这些**只对真书成立**的操作一律看这个判定。有两处漏判会
        直接损坏数据，必须走这里：
          - apply_highlight_selections：书页的彩色高亮会被画到卡片上（一眼露馅）
          - on_viewport_press / on_viewport_release：在卡片上拖选会把**卡片文字按卡片偏移
            写进这本书的划线存档**（数据被写坏）
        """
        return bool(self.safe_mode or self.review_mode or self.feed_mode)

    # --- 社区统一流（第三个内容页：书 / 卡片 / 社区，三者互斥，换页一律靠快照）---

    def feed_source(self):
        if not self.feed_sources:
            return None
        self.feed_source_i = max(0, min(len(self.feed_sources) - 1, self.feed_source_i))
        return self.feed_sources[self.feed_source_i]

    def feed_source_label(self):
        s = self.feed_source()
        return s.label if s else ""

    def feed_image_dir(self):
        src = self.feed_source()
        if src is None:
            return ""
        try:
            return str(src.image_base() or "")
        except Exception:
            return ""

    def feed_source_note(self):
        """来源自己的"这次少了谁 / 这次是不是旧缓存"提示（页脚说清楚，其余内容照常看）。

        这不是错误弹窗：缺的那一条就是"这个站现在拿不到"，旧缓存那条就是"网又不行了，
        先看上次拿到的"。"""
        src = self.feed_source()
        if src is None:
            return ""
        errs = list(getattr(src, "errors", None) or [])
        if not errs:
            one = getattr(src, "last_error", "")
            errs = [one] if one else []
        # 旧缓存：可能是这个来源自己（单来源页），也可能是混流里某一家（混流把 key 收在 stale 里）
        stale = bool(getattr(src, "served_stale", False))
        keys = set(getattr(src, "stale", None) or [])
        if keys:
            stale = True
        bits = []
        if len(errs) == 1:
            bits.append(errs[0])
        elif len(errs) > 1:
            bits.append("%d 个来源没连上（%s）" % (len(errs), errs[0]))
        if stale:
            bits.append("用的是上次的缓存")
        # "要登录但没配"是一条状态，不是错误：页脚说一句，免得人对着 NGA 那一片空白猜原因。
        if getattr(src, "needs_auth", False) and not getattr(src, "has_auth", False):
            bits.append("这个来源要 Cookie（feed_auth.json）")
        return "；".join(bits)

    def feed_status_text(self):
        if not FEED_OK or self.feed_nav is None:
            return FEED_IMPORT_HINT or "社区统一流不可用"
        err = getattr(self, "feed_error", "")
        if err:
            return f"取数失败：{err}"
        base = feed_mod.status_text(self.feed_nav, self.feed_source_label())
        note = self.feed_source_note()
        return f"{base}｜{note}" if note else base

    def feed_load(self, what, post=None, fresh=False):
        """社区页取数：一律后台线程 + 信号回主线程。

        批次 A 的来源是离线夹具（读本地 JSON），但走的**和真实来源完全同一条路**——
        省得等真网络接上来才发现线程/信号这套接错了地方。

        `fresh=True` 时这一趟**不吃缓存**（人按 R 要的就是"现在这一下"）：列表缓 5 分钟、
        正文缓一天，以前按 R 只是把缓存又读了一遍，屏幕上当然什么都不变——真人报的
        "怎么不支持刷新"就是这个。开关是线程本地的（见 `feed_net.set_fresh`）。"""
        if not FEED_OK or self.feed_nav is None:
            return
        # 注意：**不能**在这里因为 feed_busy 就 return。上一次取数还在飞的时候点进一条帖子，
        # 这一下会被静默吞掉：页面停在列表那条帖子的空壳上（正文空、评论空、没有下一页），
        # 而且没有任何机制会再补一次——看起来就是"点进去了，但评论一直没有、滚到底也不加载"。
        # 交给下面那段"记进 feed_pending，等这次回来立刻补上"。
        nav = self.feed_nav
        src = self.feed_source()
        if src is None:
            return
        if what == "scores":
            # 只把列表里那些比赛的比分补一遍（不改列表本身、不动光标）
            fn = getattr(src, "live_scores", None)
            if fn is None or nav.view != "list" or not nav.posts:
                return
            gen, tag = self.feed_gen, getattr(src, "key", "")
            snapshot = list(nav.posts)
            self.feed_busy = True

            def work_scores():
                feed_net.set_fresh(True)
                try:
                    self.feed_data_signal.emit("scores", (fn(snapshot), gen, tag))
                except Exception as e:
                    try:
                        self.feed_data_signal.emit("error", (str(e), gen, tag))
                    except Exception:
                        pass
                finally:
                    feed_net.set_fresh(False)

            threading.Thread(target=work_scores, daemon=True).start()
            return
        if what == "more" and not nav.more:
            return
        if what == "comments" and not nav.c_more:
            return
        # 详情取谁：**先看 nav.post**（详情页当前这一条），没有再退回列表选中项。
        # 只用 nav.selected() 会踩到"详情里再进一层"（知乎回答 → 该问题的全部回答）：
        # 那时列表选中项还是那个回答，于是点标题进了问题页，又被回答的正文盖了回去。
        target = (post or nav.post or nav.selected()) if what == "detail" else None
        if what == "detail" and target is None:
            return
        if what == "comments":
            target = nav.post                  # 评论翻页永远翻"当前这一条"的评论
            if target is None:
                return
        if self.feed_busy:
            # 上一次还没回来。**不能直接丢**：切换来源或者快速连按的时候丢掉一次，
            # 页面就空着（或停在上一家的内容上）而且没有任何机制会再补一次——实测踩到过。
            # 记下来，等这次回来立刻补上。
            self.feed_pending = (what, target)
            return
        channel = nav.channel if what in ("list", "more") else None
        cursor = (nav.cursor if what == "more"
                  else nav.c_cursor if what == "comments" else None)
        tag = getattr(src, "key", "")     # 这次取的是哪一家：回来时要核对
        gen = self.feed_gen               # 这次取的是哪一"代"视图：回来时也要核对
        memo_key = (("list", tag, self._feed_memo_channel(channel), cursor or "")
                    if what in ("list", "more")
                    else ("comments", tag, target.id if target is not None else "", cursor or "")
                    if what == "comments"
                    else ("detail", tag, target.id if target is not None else ""))

        # 会轮换的流（知乎的推荐/关注）第一页不进内存 memo：90 秒内再进来还是那几条，
        # 正是真人报的"刷来刷去都是那几条"。往下翻的那几页照旧记着（同一个地址内容一样）。
        rotate = bool(what == "list" and channel and not cursor
                      and callable(getattr(src, "rotates", None)) and src.rotates(channel))

        # 快路径：内存里有这一份就先画（0 毫秒），再照旧去取。
        # 这不是"不刷新"——取回来的内容一般一样（缓存命中），一样就不重排；
        # 真变了（新帖子/新评论）才重排。人按 R 时 fresh=True，这条路直接跳过。
        if not fresh and not rotate and what != "comments":   # 评论翻页只有"下一页"，没有快路径可走
            hit = self._feed_memo.get(memo_key)
            if hit is not None:
                payload0, when0 = hit
                if what in ("list", "more"):
                    posts0, nxt0, append0 = payload0
                    self.on_feed_data("list", (posts0, nxt0, append0, gen, tag))
                else:
                    p0, c0, n0 = payload0
                    self.on_feed_data("detail", (p0, c0, n0, gen, tag))
                if time.time() - when0 < self.FEED_MEMO_TTL:
                    # 刚取过：这一趟连请求都不用发（磁盘 TTL 到没到都不管，按 R 才强制重取）。
                    # 切栏目、退回列表、反复进同一个帖子，全在这一步就是 0 请求。
                    return

        self.feed_busy = True

        def work():
            feed_net.set_fresh(fresh)
            try:
                if what in ("list", "more"):
                    if self.feed_search_text:
                        # 搜索：走来源自己的 `search()`。栏目位只是显示用的「搜索：词」，
                        # 不当参数传给 `list()`——不然每个来源都得改一遍 list 的签名。
                        fn = getattr(src, "search", None)
                        if fn is None:
                            raise feed_net.FeedNetError("这个社区没有搜索")
                        posts, nxt = fn(self.feed_search_text, cursor)
                    else:
                        posts, nxt = src.list(channel, cursor)
                    if not fresh and not rotate:
                        self._feed_memo_put(memo_key, (posts, nxt, what == "more"))
                    self.feed_data_signal.emit("list", (posts, nxt, what == "more", gen, tag))
                elif what == "comments":
                    cmts, _why, nxt = feed_mod.source_comments_page(src, target, cursor)
                    self.feed_data_signal.emit("comments", (cmts, nxt, gen, tag))
                    # 提前渲染：列表刚回来就把第一条的正文/评论预取回来放着。
                else:
                    ev, mine = self._feed_lock(memo_key)
                    if not mine and not fresh:
                        ev.wait(20)      # 预取正在取这一条：等它，别重复发请求
                    try:
                        p, _ = src.detail(target)
                        cmts, _why, cnxt = feed_mod.source_comments_page(src, target, None)
                        if not fresh:
                            self._feed_memo_put(memo_key, (p, cmts, cnxt))
                        self.feed_data_signal.emit("detail", (p, cmts, cnxt, gen, tag))
                    finally:
                        if mine:
                            self._feed_unlock(memo_key, ev)
            except Exception as e:
                try:
                    self.feed_data_signal.emit("error", (str(e), gen, tag))
                except Exception:
                    pass
            finally:
                feed_net.set_fresh(False)


        threading.Thread(target=work, daemon=True).start()

    def _feed_lock(self, key):
        """同一条内容只让一个线程去取。返回 (Event, 我是不是第一个)。"""
        try:
            ev = self._feed_inflight.get(key)
            if ev is None:
                ev = threading.Event()
                self._feed_inflight[key] = ev
                return ev, True
            return ev, False
        except Exception:
            return threading.Event(), True

    def _feed_unlock(self, key, ev):
        try:
            self._feed_inflight.pop(key, None)
            ev.set()
        except Exception:
            pass

    def feed_post_at(self, pos):
        """鼠标底下是列表里的哪一条（不在列表页、或者点的是空白就 None）。"""
        nav = self.feed_nav
        if nav is None or nav.view != "list" or not nav.posts:
            return None
        try:
            block_no = self.text_edit.cursorForPosition(pos).blockNumber()
            hit = None
            for obj, kind, cur in self.feed_item_blocks():
                if cur.blockNumber() <= block_no:
                    hit = (obj, kind)
                else:
                    break
        except Exception:
            return None
        if hit is None or hit[1] != "post":
            return None
        return hit[0]

    def feed_warm_soon(self, post):
        """光标落到某条上：等它停 180ms 再把正文取回来（扫过去的时候不会乱发请求）。"""
        if post is None or not self.feed_mode or not self._feed_warm_enabled():
            return False
        nav = self.feed_nav
        if nav is None or nav.view != "list":
            return False
        if self._feed_warm_post is not None and str(self._feed_warm_post.id) == str(post.id):
            return False
        self._feed_warm_post = post
        self._feed_warm_timer.start()
        return True

    def _feed_warm_enabled(self):
        return True

    def _feed_warm_now(self):
        post = self._feed_warm_post
        self._feed_warm_post = None
        if post is not None:
            self.feed_warm(post)
        return False

    def feed_warm(self, post=None):
        """把一条帖子的正文 + 评论提前取回来放在内存里（人按回车时就是 0 毫秒）。

        和"人按下的那次"共用 `_feed_lock`：同一条只会有一个线程在取，绝不会各发一遍请求。
        """
        nav = self.feed_nav
        if not self.feed_mode or nav is None:
            return False
        if post is None:
            post = nav.selected()
        if post is None:
            return False
        try:
            tag = getattr(self.feed_source(), "key", "")
            key = ("detail", tag, post.id)
            if key in self._feed_memo or key in self._feed_inflight:
                return False
            ev, mine = self._feed_lock(key)
            if not mine:
                return False
            src = self.feed_source()
            gen = self.feed_gen

            def work():
                try:
                    dp, _e = src.detail(post)
                    cm, _c, cnxt = feed_mod.source_comments_page(src, post, None)
                    self._feed_memo_put(key, (dp, cm, cnxt))
                    self.feed_data_signal.emit("prefetch", (dp, cm, cnxt, gen, tag))
                except Exception:
                    pass
                finally:
                    self._feed_unlock(key, ev)

            threading.Thread(target=work, daemon=True).start()
            return True
        except Exception:
            return False

    def feed_warm_top(self, posts=None, n=3):
        """列表回来：串着把前 n 条的正文取回来（一条一条来，别一上来就并发打人家）。

        人看列表的这几秒正好用来预热——等他点的时候前几条已经是 0 毫秒。
        同一条永远只取一次（`_feed_lock`），换来源/换栏目/进详情就立刻收手。
        """
        nav = self.feed_nav
        if not self.feed_mode or nav is None:
            return False
        try:
            posts = list(posts or nav.posts)[:n]
        except Exception:
            return False
        if not posts:
            return False
        src = self.feed_source()
        tag = getattr(src, "key", "")
        gen = self.feed_gen

        def work():
            for p in posts:
                if gen != self.feed_gen or tag != getattr(self.feed_source(), "key", ""):
                    return
                key = ("detail", tag, p.id)
                if key in self._feed_memo:
                    continue
                try:
                    ev, mine = self._feed_lock(key)
                    if not mine:
                        continue
                    try:
                        dp, _e = src.detail(p)
                        cm, _c, cnxt = feed_mod.source_comments_page(src, p, None)
                        self._feed_memo_put(key, (dp, cm, cnxt))
                        self.feed_data_signal.emit("prefetch", (dp, cm, cnxt, gen, tag))
                    finally:
                        self._feed_unlock(key, ev)
                except Exception:
                    continue

        threading.Thread(target=work, daemon=True).start()
        return True

    def _feed_memo_put(self, key, value):
        """存一份到内存（带取到的时间）。只留最近 80 份，再多就丢最旧的。"""
        try:
            self._feed_memo[key] = (value, time.time())
            if len(self._feed_memo) > 80:
                for k in list(self._feed_memo)[:len(self._feed_memo) - 80]:
                    self._feed_memo.pop(k, None)
        except Exception:
            pass

    def _feed_sig_now(self):
        """当前视图的内容签名：一样就不再 setHtml（省掉一次重排，也不让滚动条归位）。"""
        nav = self.feed_nav
        if nav is None:
            return None
        if nav.view == "detail":
            p = nav.post
            roots = nav.roots or []
            body = getattr(p, "body", None) or []
            # 正文按**内容**算签名，不是只数字数：同长度的变化（比分 72 → 74、剩2:41 → 剩2:28）
            # 以前会被当成"没变"，屏幕上就一直是那一刻的比分，非要人按 R 才换
            # （真人："点进去文字直播总是停留在某个时刻的比分"）。
            digest = hashlib.sha1(
                "\n".join(b.text or "" for b in body).encode("utf-8")).hexdigest()
            # 摘要那一行也是比分（详情页标题下面那行），以前它变了不算"变了"
            return ("detail", getattr(p, "id", ""), getattr(p, "excerpt", ""), len(body),
                    digest, len(roots), sum(c.total() for c in roots))
        posts = nav.posts or []
        return ("list", getattr(nav, "channel", ""), nav.view, len(posts),
                tuple(p.id for p in posts))

    def on_feed_data(self, kind, payload):
        """取数回来了（QueuedConnection 保证这里是主线程）。"""
        if kind == "children":
            # 子评论只是"往这棵树里接一条"，不参与整页取数的 busy 标记和代次核对
            self._on_feed_children(payload)
            return
        self.feed_busy = False
        if kind == "list":
            posts, nxt, append, gen, tag = payload
        elif kind == "detail":
            post, cmts, cnxt, gen, tag = payload
        elif kind == "scores":
            mapping, gen, tag = payload
        elif kind == "comments":
            cmts, nxt, gen, tag = payload
        elif kind == "prefetch":
            # 预取只是"提前放在手边"：只有当人此刻正好站在这条帖子的详情页上才算数，
            # 否则安静丢掉（他已经翻到别处了，拿旧数据去改导航会把人家正在看的内容换掉）。
            dp, cm, cnxt, pgen, ptag = payload
            nav0 = self.feed_nav
            if (pgen == self.feed_gen and self.feed_mode and nav0 is not None
                    and nav0.view == "detail" and nav0.post is not None
                    and str(nav0.post.id) == str(dp.id)
                    and ptag == getattr(self.feed_source(), "key", "")):
                self.on_feed_data("detail", (dp, cm, cnxt, pgen, ptag))
            return
        elif kind == "boards":
            boards, gen, tag = payload
        else:
            msg, gen, tag = payload
        # 两道核对，缺一不可：
        #   来源对不上 = 这是上一家的结果（切换来源时旧请求还在飞，一定会发生）；
        #   代次对不上 = 结果回来之前视图已经换了（打开详情/退回列表/重新拉取），
        #                拿它去改导航状态就会把人家刚打开的详情冲掉、或者把视图弹回详情。
        gone = gen != self.feed_gen or (bool(tag) and tag != getattr(self.feed_source(), "key", ""))
        if not self.feed_mode:
            self.feed_pending = None
            return                                  # 人已经切走了，结果和排队一起丢
        if kind == "boards":
            # 板块表回来 → 弹可搜索的选择器。它不改视图，所以只核对来源（代次变了也要丢：
            # 那说明中途换了来源/栏目，此刻弹出来的列表已经对不上了）
            pending = self.feed_board_pending
            self.feed_board_pending = False
            log_event("社区：板块表拿到 %d 条（来源 %s，还用得上=%s）"
                      % (len(boards or []), tag, pending and not gone))
            if gone or not pending:
                return
            self.feed_board_picker()
            return
        if gone:
            # 这一趟的结果不要了（人已经换了一页/换了来源）。但"到底自动续页"的闸得放回去：
            # 它是在发请求时关上的，只有数据回来才开——结果被丢掉就永远关着，从此滚到底
            # 再也不响。真人报的"评论很多，到底了不自动加载"就是这一条（一次续页正好被丢）。
            self.feed_more_armed = True
            pend = self.feed_pending
            self.feed_pending = None
            if pend is not None:
                self.feed_load(pend[0], pend[1])    # 排队的那次优先，别把人家的回车吃掉
            elif self.feed_nav.stale:
                self.feed_load("detail" if self.feed_nav.view == "detail" else "list")
            return
        if kind == "error":
            self.feed_error = str(msg)
            log_event(f"社区取数失败: {msg}")
            if self._feed_live_watching():
                # 5 秒一拍的重取失败了：退让，别每 5 秒撞一次站点。
                # 成功的那一拍会把它清零（见下面的 detail 分支）。
                self._feed_live_fail = min(4, int(self._feed_live_fail) + 1)
                _gap = min(30, 2 ** (self._feed_live_fail + 1))
                self._feed_live_retry_at = time.time() + _gap
                log_event("直播重取失败（第 %d 次），%d 秒后再试"
                          % (self._feed_live_fail, _gap))
            self.feed_more_armed = True              # 失败了也放回闸：下次到底还该再试一次
            if self.feed_board_pending:              # 拉板块表失败：这不该让整页变成"取数失败"
                self.feed_board_pending = False
                self.feed_error = ""
                self.review_hint("板块列表没拉到（%s）" % str(msg)[:40], 2000)
        else:
            self.feed_error = ""
            nav = self.feed_nav
            if kind == "list":
                for _p in (posts or []):
                    _ex = getattr(_p, "excerpt", "") or ""
                    if _ex:
                        _new2 = self._live_newest((tag, getattr(_p, "id", "")), _ex)
                        if _new2 != _ex:
                            _p.excerpt = _new2
                if not append:
                    nav.reset()
                    nav.add_page(posts, nxt)
                    if nav.posts:
                        self.feed_warm_top(nav.posts)    # 顺手把前三条的正文取回来放着
                else:
                    nav.add_page(posts, nxt)
                # 新一页到了：重新武装"到底自动续页"（每次到底只发一次）
                self.feed_more_armed = True
            elif kind == "detail":
                _live_text = (getattr(post, "excerpt", "") or "")
                if not _live_text:
                    _b = getattr(post, "body", None) or []
                    _live_text = next((b.text for b in _b if getattr(b, "text", "")), "")
                if self._live_guard((tag, getattr(post, "id", "")), _live_text):
                    nav.set_detail(post, cmts, cnxt)
                # 详情也算"一页取回来了"：进帖子之后往下滚到底，评论得能接着续
                self.feed_more_armed = True
                self._feed_live_fail = 0        # 这一拍成了：退让清零
                self._feed_live_retry_at = 0.0
            elif kind == "comments":
                nav.add_comments(cmts, nxt)
                self.feed_more_armed = True        # 新一页到了：重新武装"滚到底续页"
            elif kind == "scores":
                # 比分变了就重画（列表签名只看条数，所以这里显式判一次）
                changed = False
                for _p in (nav.posts or []):
                    new = (mapping or {}).get(str(_p.id))
                    if new and new != (_p.excerpt or ""):
                        _new2 = self._live_newest((tag, _p.id), new)
                        if _new2 != (_p.excerpt or ""):
                            _p.excerpt = _new2
                            changed = True
                self._feed_live_fail = 0
                self._feed_live_retry_at = 0.0
                if changed:
                    self.render_feed()
                    self.update_review_bar()
                    return
            if kind != "scores" and self._feed_sig_now() != self._feed_sig:
                self.render_feed()
            if kind == "detail" and self.feed_detail_top:
                # 正文/评论到齐、版面变高了：从顶部读起（不是停在第一条评论上）
                self.feed_detail_top = False
                self.feed_scroll_top()
        if kind in ("list", "detail"):
            self._feed_refresh_done()
        # 排队的那次现在补上（切来源、快速按键都靠它才不丢内容）
        pend = self.feed_pending
        self.feed_pending = None
        if pend is not None:
            self.feed_load(pend[0], pend[1])
        self.update_review_bar()

    def render_feed(self):
        """社区页唯一的渲染入口：列表和详情都从这里出去，排版统一由 apply_feed_style 兜。"""
        if not FEED_OK or self.feed_nav is None:
            return
        nav = self.feed_nav
        theme = self.feed_theme()
        if nav.view == "detail":
            html = feed_mod.render_detail(nav.post, nav, theme)
        else:
            html = feed_mod.render_list(nav.posts, nav, theme)
        before = None
        try:
            before = int(self.text_edit.verticalScrollBar().value())
        except Exception:
            before = None
        try:
            h_before = int(self.text_edit.horizontalScrollBar().value())
        except Exception:
            h_before = 0
        doc = self.text_edit.document()
        doc.setDefaultStyleSheet("")
        base = self.feed_image_dir()
        if base:
            doc.setBaseUrl(QUrl.fromLocalFile(base + os.sep))
        self.text_edit.setHtml(html)
        if base:
            doc.setBaseUrl(QUrl.fromLocalFile(base + os.sep))   # setHtml 之后再钉一次（同卡片那套）
        self.apply_feed_style()
        self.feed_highlight()
        self.update_review_bar()
        self._feed_sig = self._feed_sig_now()
        want = self.feed_restore_pos
        self.feed_restore_pos = None
        same_screen = want is None
        if want is None:
            # 同一屏重画（到底续了一页、追加评论、摊开子回复）：位置**不能动**。
            # `setHtml` 一律把滚动条打回 0，以前只在列表里补这一下，详情里就没人管——
            # 于是读评论时往下翻一页，屏幕直接跳回顶上（人报的"下翻加载评论会跳屏到
            # 评论区第一条"）。要"从头读"的地方都显式给了 `feed_restore_pos = 0`。
            want = before
        # 横向只在"同一屏重画"时保留：换了帖子/切了视图就回最左边。
        # （不保留的话，比赛进行中每 5 秒静默重画一次，正在看的右边那几列会被拉回最左）
        self._feed_h_before = h_before if same_screen else 0
        if want or self._feed_h_before:
            # 文档刚换完，高度还没算出来，得等这一轮事件走完再滚；期间要是又有人
            # 明确要求"回顶部"（feed_scroll_top），这次恢复就作废，别把它拽回去。
            self._feed_pending_scroll = want
            QTimer.singleShot(0, self._feed_apply_pending_scroll)
        else:
            self._feed_pending_scroll = None      # 这一次明确不要恢复，别让上一次的排单生效
        if getattr(self, "feed_live_timer", None) is not None:
            self.feed_live_watch()

    def _feed_live_mode(self):
        """此刻要不要自己重取：`detail` = 看一场没打完的球；`list` = 赛程列表里有进行中的；`""` = 不用。"""
        nav = self.feed_nav
        if not self.feed_mode or nav is None:
            return ""
        if nav.view == "detail":
            post = nav.post
            return "detail" if (post is not None and "进行中" in (post.tags or [])) else ""
        if nav.view == "list" and getattr(self.feed_source(), "live_scores", None) is not None:
            # 列表本身缓存 5 分钟，进行中的比分得自己补（真人："赛程的比分应该会刷新"）
            if any("进行中" in (p.excerpt or "") for p in (nav.posts or [])):
                return "list"
        return ""

    def _feed_live_watching(self):
        """此刻是不是"还有活的东西在看"（定时重取、失败退让都看这一条）。"""
        return bool(self._feed_live_mode())

    def _live_guard(self, key, text):
        """这份比分能盖到屏幕上吗？站点有时会把**更旧的快照**回给你。

        实测同一场比赛在几分钟里取到过 `87 - 72 第三节剩2:41`、`95 - 86 第四节剩9:24`、
        `102 - 90 第四节剩6:57` 三份（不同节点、不同年龄），所以刷新完切走再回来会"变回去"。
        比分不会往回走、同一节的剩余时间只会变少：更小就是更旧，旧的不许盖新的。
        读不出进度的（别的来源、没有比分）一律放行——不猜。
        """
        import feed_sources as _fs
        prog = _fs.hupu_progress(text)
        if prog is None:
            return True
        k = str(key)
        best = self._feed_live_best.get(k)
        if best is not None and prog < best[0]:
            return False
        if len(self._feed_live_best) > 300:          # 一天的比赛不会这么多，顺手清一清
            for _k in list(self._feed_live_best)[:100]:
                self._feed_live_best.pop(_k, None)
        self._feed_live_best[k] = (prog, text)
        return True

    def _live_newest(self, key, text):
        """整页换新的时候用：这份比见过的旧，就顶回见过的那份。"""
        if self._live_guard(key, text):
            return text
        best = self._feed_live_best.get(str(key))
        return best[1] if best else text

    def feed_live_watch(self):
        """按当前视图决定直播那张表要不要走，走多快：

        详情（看一场没打完的球）**5 秒**；赛程列表只把比分补一遍，**20 秒**（一天一个请求）。
        其它情况 → 停。"""
        timer = getattr(self, "feed_live_timer", None)
        if timer is None:
            return
        mode = self._feed_live_mode()
        if not mode:
            if timer.isActive():
                timer.stop()
            if (self._feed_live_mode_was == "detail"
                    and self.feed_nav is not None and self.feed_nav.view == "detail"):
                # 刚打完：最后再问一次，把终场比分/技术统计落到屏幕上（不然停在倒数第二拍）
                self.feed_load("detail", fresh=True)
            self._feed_live_mode_was = ""
            return
        self._feed_live_mode_was = mode
        want = 5000 if mode == "detail" else 20000
        if timer.interval() != want:
            timer.setInterval(want)
        if not timer.isActive():
            timer.start()

    def feed_live_tick(self):
        """5 秒到点：还在看一场没结束的球，就静默重取这一条（位置由 render_feed 保）。

        5 秒一拍是真人定的（先说 2 秒，看下来觉得太密，改成 5 秒）。这么密得自己兜住两件事：

        1. 上一拍还没回来（`feed_busy`）就**跳过**这一拍——绝不把请求排队堆起来；
        2. 连着失败就退让（2→4→8→16→30 秒封顶，成功一拍立刻清零），
           否则站点一限流，就是每 2 秒撞一次，屏幕上还尽是"取数失败"。

        "每 5 秒"不等于"每 5 秒抖一下"：内容没变时连重排都不会发生
        （`_feed_sig_now` 比签名，见 on_feed_data），真出现了新回合才重画，
        滚动位置仍由 render_feed 接着。
        """
        mode = self._feed_live_mode()
        if not mode:
            self.feed_live_timer.stop()
            self._feed_live_fail = 0
            self._feed_live_retry_at = 0.0
            return
        if time.time() < float(self._feed_live_retry_at or 0):
            return                    # 刚才连着失败：退让还没到点，这一拍不发请求
        if self.feed_busy:
            return                    # 上一次还没回来：这一拍跳过，下一拍再说
        self.feed_load("scores" if mode == "list" else "detail", fresh=True)

    def toggle_solid_bg(self):
        """融景「背景用实色」开关：按一下不透明、再按一下几乎全透。

        只在融景（自动配色）下看得见效果；不在融景时也照样翻配置，切过去就按新值走，
        不会出现"按了没反应、进设置发现勾也变了"这种两套状态。设置里那个勾读的就是
        同一个 `auto_bg_solid`，两边永远一致。
        """
        on = not bool(self.config.get("auto_bg_solid", False))
        self.config["auto_bg_solid"] = on
        try:
            self.save_config()
        except Exception:
            pass
        dlg = getattr(self, "settings_dialog", None)
        try:
            if dlg is not None:
                dlg.config["auto_bg_solid"] = on
                dlg.check_solid_bg.blockSignals(True)
                dlg.check_solid_bg.setChecked(on)
                dlg.check_solid_bg.blockSignals(False)
        except Exception:
            pass
        if self.config.get("auto_mode"):
            self.apply_style()          # 立刻换底色（实色档连幽灵淡出那条也一起换）
        log_event("融景实色：%s" % ("开（不透明）" if on else "关（几乎全透）"))

    def toggle_lowkey(self):
        """有图 ↔ 无图（低调显示）：当场生效，不用进设置再保存。

        图要不要落地是**取数那一刻**就定了的（缓存里存的是"要不要图"的答案），所以
        无图 → 有图 得把手边那份清掉重取；反过来只要重排一次（[图] 占位是渲染时换的）。
        """
        on = not bool(self.config.get("feed_lowkey", False))
        self.config["feed_lowkey"] = on
        for _src in (self.feed_sources or []):
            try:
                _src.images_off = on        # 当场生效，不用重启
            except Exception:
                pass
        try:
            self.feed_lowkey_check.setChecked(on)      # 设置里那个勾跟着走，别下次保存又翻回去
        except Exception:
            pass
        try:
            self.save_config()
        except Exception:
            pass
        log_event("低调显示：%s" % ("开（无图）" if on else "关（有图）"))
        if not self.feed_mode or self.feed_nav is None:
            return                          # 不在社区页：下次打开就是新的那一种
        if on:
            self.render_feed()              # 手里这页已经有图：重排就换成 [图] 占位
            return
        try:
            self._feed_memo.clear()
        except Exception:
            pass
        self.feed_load("detail" if self.feed_nav.view == "detail" else "list", fresh=True)

    def feed_toggle_view(self):
        """文字直播 ↔ 数据统计（只有这一场支持切换的来源才动）。

        切完必须把内存里那份旧详情**扔掉**：`feed_load` 的快路径按 (detail, 来源, id) 取，
        不扔的话按下 T 只是把刚看过的那份又画一遍，看起来像"没反应"。"""
        nav = self.feed_nav
        if not self.feed_mode or nav is None or nav.view != "detail" or nav.post is None:
            return False
        src = self.feed_source()
        fn = getattr(src, "toggle_detail_view", None)
        if fn is None:
            return False
        try:
            view = fn(nav.post)
        except Exception as exc:
            log_event("切换文字直播/数据统计失败：%s" % exc)
            return False
        self._feed_memo.pop(("detail", getattr(src, "key", ""), nav.post.id), None)
        self.feed_load("detail")
        log_event("这一场切到：%s" % ("数据统计" if view == "stats" else "文字直播"))
        return True

    def feed_view_label(self):
        """菜单上写"现在能切到哪儿"。返回空串 = 这一页没有可切的。"""
        nav = self.feed_nav
        if not self.feed_mode or nav is None or nav.view != "detail" or nav.post is None:
            return ""
        src = self.feed_source()
        ask = getattr(src, "detail_view", None)
        if ask is None or getattr(src, "toggle_detail_view", None) is None:
            return ""
        try:
            view = ask(nav.post)
        except Exception:
            return ""
        return "📝 看文字直播（T）" if view == "stats" else "📊 看数据统计（T）"

    def apply_feed_style(self):
        """社区页排版：左对齐、不首行缩进、行距沿用阅读设置；卡片间距和评论缩进由 HTML 自带。

        字体用 `feed_font()`（默认跟书页一样，可单独设），**不能改坏书页**：这里只动
        text_edit 的字体和文档格式，书页回来时会整套重排（见 restore_book_state / _reset_page_layout）。

        **只 merge 这三样，绝不碰 block 的 margin**：`mergeBlockFormat` 会把 modifier 里
        显式设过的属性盖进每个块，一旦这里 setTopMargin(0)/setBottomMargin(0)，
        HTML 里卡片之间、评论之间的间距会被整片抹平，一屏挤成一大坨。
        （卡片页那张卡只有一块内容，所以那边可以这么写，这里不行。）"""
        self.text_edit.setFont(self.feed_font())
        bf = QTextBlockFormat()
        bf.setLineHeight(max(100, int(self.config.get("line_spacing", 160))),
                         QTextBlockFormat.ProportionalHeight)
        bf.setAlignment(Qt.AlignLeft)
        bf.setTextIndent(0)
        cur = QTextCursor(self.text_edit.document())
        cur.select(QTextCursor.Document)
        cur.mergeBlockFormat(bf)
        self.apply_page_margins(cut=False)   # 社区流是滚动的，不做书页那种"退到整行"的底部裁切

    def feed_text_color(self):
        """社区页要用的正文颜色 = **正文此刻实际在用的颜色**。

        透明窗口下这个值不能只看 config 里的初始值：auto（变色龙）模式会把正文换成纯黑或
        纯白（按背景亮度定），幽灵模式还带透明度——浅灰字压在浅色背景上就是"看不清"。
        取值顺序：正文控件当前调色板 → auto 模式按背景亮度算黑/白 → config.text_color。
        """
        col = None
        try:
            col = self.text_edit.palette().color(QPalette.Text)
            if (not col.isValid()) or col.alpha() == 0:
                col = None
        except Exception:
            col = None
        if col is None and self.config.get("auto_mode"):
            bg = getattr(self.content_frame, "auto_bg_fill", None)
            if bg is not None and bg.isValid():
                bright = 0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()
                col = QColor(0, 0, 0) if bright > 128 else QColor(255, 255, 255)
                col.setAlpha(int(self.config.get("opacity", 0.9) * 255))
        if col is None:
            col = QColor(str(self.config.get("text_color") or ""))
        if not col.isValid():
            col = QColor(216, 216, 216)
        return f"rgba({col.red()}, {col.green()}, {col.blue()}, {col.alpha()})"

    def feed_font(self):
        """社区页自己的字体：**没配就是界面无衬线字体栈 + 15px**，不再跟着书页走。

        以前没配就完全跟书页：书页为了读长文会把字号调到 14pt 上下、字体常是宋体，
        搬到列表上就是"每屏两条巨字"，真人原话是"帖子太难看"。社区页是浏览界面，
        和正文本来就不是一类东西，所以各用各的默认值。

        两个键各自独立：只配字号就只换字号，字体用界面栈。取值夹在 11~22，
        免得 config.json 里手写个 0 或 999 把页面弄成一行一个字。
        """
        fam = resolve_font_family(str(self.config.get("feed_font_family")
                                      or "").strip() or "Microsoft YaHei UI")
        scheme = {}
        try:
            scheme = dict(feed_mod.FEED_TYPE_SCHEMES.get(feed_mod.feed_scheme_key(self.config))
                          or {})
        except Exception:
            scheme = {}
        try:
            size = int(self.config.get("feed_font_size") or 0)
        except (TypeError, ValueError):
            size = 0
        if not 11 <= size <= 22:
            # 没单独配字号：吃方案自己的正文字号（灵犀 16 / DSH 14 / 经典 15）
            size = int(scheme.get("body") or getattr(feed_mod, "FEED_SIZE_DEFAULT", 15))
        _feed_font = QFont(fam)
        _feed_font.setPixelSize(max(11, int(size)))     # 和 feed.py 写进 HTML 的 px 一致
        return _feed_font

    def feed_theme(self):
        # 主题自己去读 `feed_font_size` / `feed_font_family`（见 feed.theme_from_config），
        # 这里只把**正文此刻实际的颜色**递进去：auto/幽灵模式会换色，靠 config 猜就不准了。
        theme = feed_mod.theme_from_config(dict(self.config or {}),
                                           max(240, self.width() - 40),
                                           text_color=self.feed_text_color())
        # 这一页是不是"某个回答"，标题（= 那个问题）能不能点进去看全部回答
        theme["title_link"] = bool(self.feed_question_id())
        return theme

    def feed_item_blocks(self):
        """把"每条一段定位文本"落成文档里的光标，按文档顺序：[(对象, 类型, 光标)]。

        **顺序查找**（每次从上一处接着往下找）而不是全文 find：两条同名作者、同一时间的
        评论表头一模一样，全文 find 永远只命中最早那条——高亮就会一直粘在它上面。
        鼠标点选也吃这份序列，于是"哪一条在哪儿"只有一份答案。
        """
        if not FEED_OK or self.feed_nav is None:
            return []
        doc = self.text_edit.document()
        out = []
        cur = QTextCursor(doc)
        cur.movePosition(QTextCursor.Start)
        for obj, kind, needle in feed_mod.item_needles(self.feed_nav):
            if not needle:
                continue
            hit = doc.find(needle, cur)
            if hit.isNull():
                # 兜一层：来源文本里的空白可能被 Qt 折成半角空格（`　`→` `）
                flat = " ".join(needle.split())
                if flat and flat != needle:
                    hit = doc.find(flat, cur)
            if hit.isNull():
                continue
            out.append((obj, kind, hit))
            cur = hit
        return out

    def feed_current_block(self):
        nav = self.feed_nav
        if nav is None:
            return None
        target = nav.current_comment() if nav.view == "detail" else nav.selected()
        if target is None:
            return None
        for obj, _kind, cur in self.feed_item_blocks():
            if obj is target:
                return cur
        return None

    def feed_click(self, pos, force=False):
        """鼠标点在社区页上：**点一下就到**——列表里点帖子就进去，详情里点评论就折叠/展开。

        以前详情的写法是"第一次只换选中、再点同一条才折叠"，真人一句话点破：
        "折叠和展开都需要点两次，一次就好了"。这套双击语义是从 reddit 网页搬来的，
        但这个窗口不是网页：选中是一个看不见的状态（只有字色变一点），人点一下没反应
        只会再点一次，还以为是坏了。现在点评论 = 折叠/展开（顺带把它变成当前条目）。

        这里以前是"单击只换选中、再单击才进去"，reddit 网页确实是这样，但在这个窗口里
        它是错的：列表本身就是滚动的一整页，单击换选中会顺手把页面滚一下（见 feed_ensure_visible），
        人的感受是"点一下没反应、还跳了一下，得再点一次"——所以列表改成点一下就到。

        点在空白上不动光标；点正文里的字仍然是"选字复制"（走原来的划选路径，见 on_viewport_release）。
        """
        nav = self.feed_nav
        if nav is None:
            return False
        if getattr(self, "_feed_press_had_sel", False):
            self._feed_press_had_sel = False
            return False        # 先把字划上了再点：那是选字复制，不是折叠/进帖
        block_no = self.text_edit.cursorForPosition(pos).blockNumber()
        if nav.view == "detail" and block_no == 0 and self.feed_question_id():
            # 详情页点标题 = 进这个问题的全部回答（标题就是问题）
            return self.feed_open_question()
        hit = None
        for obj, kind, cur in self.feed_item_blocks():
            if cur.blockNumber() <= block_no:
                hit = (obj, kind)
            else:
                break
        if hit is None:
            return False
        obj, kind = hit
        cur_sel = nav.current_comment() if nav.view == "detail" else nav.selected()
        # 先把这个条目变成当前条目（双击可能点的就是别的条目）
        if kind == "comment":
            for i, (c, _d, _p) in enumerate(nav.visible_comments()):
                # 按 **id** 比，不能按对象身份：`visible_comments()` 里的"还有 N 条回复"
                # 那一行是每次现造的（cid 才是稳定的），`is` 永远不成立 → 点上去等于没选中，
                # 展开/收起就落到上一条身上。人报的"更多子评论点了没反应"就是这个。
                if c is obj or c.id == getattr(obj, "id", None):
                    nav.c_index = i
                    break
        else:
            try:
                nav.index = nav.posts.index(obj)
            except ValueError:
                return False
        if kind == "comment":
            # 评论：点一下就是折叠/展开（"一次就好了"）。光标已经在别的条目上也一样——
            # `feed_click` 开头已经把被点的那条设成了当前条目。
            # **子评论**走另一条：点它 = 折起它所在的整楼（真人 2026-10-23："点击子评论
            # 也会折叠该子评论所在的楼"）。单独收一条子回复几乎没用，收整楼才是想干的事。
            if nav.view == "detail" and not getattr(obj, "more_for", ""):
                if nav.parent_of(obj) is not None:
                    return self.feed_fold()
            return self.feed_toggle_collapse()
        # 列表：一下就到（force 也就是"双击"，走同一条路，不重复动作）
        return self.feed_open()

    def feed_highlight(self, ensure=False):
        """把选中项提亮一档（extra selections，只改字色，不铺底色块）。

        `ensure` 只有"人主动换条目"时才给（方向键、点选）：那时候把目标拉进可见区是用户
        想要的。**渲染（render_feed）一律不带它**——进帖子时第一条评论天然是"当前条目"，
        以前这里无条件 ensure，于是刚点进帖子就被滚到评论区开头（真人原话：
        "点进帖子应该在顶部，现在是直接在评论区开头"）。

        定位文本由 feed.selection_needle 给（列表是标题、评论是表头那一行），每动一次
        重算一次——所以高亮永远跟着光标走，不依赖上一次渲染出来的标记。

        **只把目标拉进可见区，不主动改滚动位置**：以前这里是无条件 feed_scroll_to，
        于是"点一下帖子"整页跟着跳（实测点第 7 条时滚动值从 1017 跳到 1187），
        看着就像"点击的定位逻辑坏了"。"""
        try:
            nav = self.feed_nav
            if nav is None:
                self.text_edit.setExtraSelections([])
                return
            theme = self.feed_theme()
            cur = self.feed_current_block()
            if cur is None:
                self.text_edit.setExtraSelections([])
                return
            sel = QTextEdit.ExtraSelection()
            sel.cursor = cur
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(theme["mark"]))
            sel.format = fmt
            self.text_edit.setExtraSelections([sel])
            if ensure:
                self.feed_ensure_visible(cur)
        except Exception:
            pass

    def feed_ensure_visible(self, cursor):
        """目标已经在"看得舒服"的区间里就一个像素都不动；不在才滚到视口 25% 处。"""
        try:
            rect = self.text_edit.cursorRect(cursor)
            vh = max(1, self.text_edit.viewport().height())
            if int(vh * 0.12) <= rect.top() and rect.bottom() <= int(vh * 0.88):
                return False
            return self.feed_scroll_to(cursor)
        except Exception:
            return False

    def feed_scroll_to(self, cursor):
        """把目标滚到视口靠上的位置。

        不移动插入点：只读页面里留一个闪烁光标，一眼就不像文档了。"""
        try:
            rect = self.text_edit.cursorRect(cursor)
            sb = self.text_edit.verticalScrollBar()
            vh = max(1, self.text_edit.viewport().height())
            target = sb.value() + rect.top() - int(vh * 0.25)
            sb.setValue(max(sb.minimum(), min(sb.maximum(), target)))
            return True
        except Exception:
            return False

    def feed_scroll_top(self):
        """换了一屏内容（进详情/切来源/切栏目）就回到最上面——不然会停在上一屏的位置。

        **不要**往 `feed_restore_pos` 里写 0：它表示"下一次重画要落到哪"，而这里通常
        没有"下一次重画"来消费它，0 就会一直留着，把后面那次"保持位置"的重画（详情里
        追加评论）也改成"不恢复"——`setHtml` 打回的 0 就留在屏幕上了（跳屏那类毛病）。
        取消排队 + 立刻 setValue(0) 已经够了。
        """
        self._feed_pending_scroll = None    # 排队中的"恢复旧位置"作废：现在就要顶部
        try:
            self.text_edit.verticalScrollBar().setValue(0)
        except Exception:
            pass

    def _feed_pos_key(self):
        return (str(getattr(self.feed_source(), "key", "")),
                str(getattr(self.feed_nav, "channel", "") or ""))

    def _feed_save_pos(self):
        """把列表此刻滚到哪记下来（按来源+板块分）。详情页不记：它是另一个页面。"""
        nav = self.feed_nav
        if nav is None or nav.view != "list" or not self.feed_mode:
            return
        try:
            self.feed_list_pos[self._feed_pos_key()] = int(
                self.text_edit.verticalScrollBar().value())
        except Exception:
            pass

    def _feed_restore_list(self):
        """从详情退回列表：先落回"进帖前滚到的那一像素"，再把人读到的那条 ensure 进可见区。

        两个都要：像素最准（人滚到哪就是哪），但列表被续页/图片撑高过时会偏，
        ensure 那一下是兜底。以前 `feed_home`（Z、以及"从回答点标题进问题再 Esc"）
        只读 `feed_list_pos`，而那个值只在"进/切来源"时记——**进帖不记**，于是退出时
        它还是 `None`：`render_feed` 把 `None` 当成"保持原样"，把**详情页的滚动位置**
        搬回列表，实际就落在顶上（真人报的"点进帖子再退出，没有回到点进去时的位置"）。
        """
        pos = self.feed_list_pos.get(self._feed_pos_key())
        self.feed_restore_pos = int(pos) if pos is not None else 0
        self.render_feed()
        cur = self.feed_current_block()
        if cur is not None:
            # 排到"像素回位"之后：那时文档高度才算稳，ensure 才不会按半截高度量
            QTimer.singleShot(0, lambda c=cur: self.feed_ensure_visible(c))

    def _feed_apply_pending_scroll(self):
        want = self._feed_pending_scroll
        self._feed_pending_scroll = None
        if want:
            self._feed_set_scroll(want)
        h = getattr(self, "_feed_h_before", 0)
        if h:
            try:
                hbar = self.text_edit.horizontalScrollBar()
                hbar.setValue(max(hbar.minimum(), min(hbar.maximum(), int(h))))
            except Exception:
                pass

    def _feed_set_scroll(self, value):
        try:
            sb = self.text_edit.verticalScrollBar()
            sb.setValue(max(sb.minimum(), min(sb.maximum(), int(value))))
        except Exception:
            pass

    def _feed_from_answer(self):
        """当前详情是不是"从某个回答点标题进来的问题页"。"""
        nav = self.feed_nav
        return bool(nav is not None and nav.stack_via and nav.stack_via[-1] == "question_from_answer")

    def feed_home(self):
        """回列表主页：详情里不管压了几层都退到底，并回到刚才读到的那一行。"""
        nav = self.feed_nav
        if nav is None or nav.view != "detail":
            return False
        if not nav.home():
            return False
        self.feed_gen += 1                  # 还在飞的详情结果不许再把视图弹回详情
        self._feed_restore_list()           # 回到点进去时那一行（以前这里会落到顶上）
        self.update_review_bar()
        return True

    def feed_scroll_comments_top(self):
        """B：跳到评论区顶部（第一条评论的表头那一行）。"""
        nav = self.feed_nav
        if nav is None or nav.view != "detail":
            return False
        vis = nav.visible_comments()
        if not vis:
            sb = self.text_edit.verticalScrollBar()
            sb.setValue(sb.maximum())        # 没有评论就停在正文末尾
            return True
        needle = feed_mod.comment_needle(vis[0][0], nav)
        if not needle:
            return False
        doc = self.text_edit.document()
        cur = QTextCursor(doc)
        cur.movePosition(QTextCursor.Start)
        hit = doc.find(needle, cur)
        if hit.isNull():
            return False
        return self.feed_scroll_to(hit)

    def _feed_switch_mark(self, kind):
        """记下"切换之前"的样子：来源下标、板块、以及列表滚到哪（Z 撤回用）。"""
        self._feed_save_pos()          # 现在是旧来源/旧栏目，位置要记在它们头上
        self.feed_switch_prev = {
            "kind": kind,
            "source_i": self.feed_source_i,
            "channel": str(getattr(self.feed_nav, "channel", "") or ""),
            "query": str(getattr(self, "feed_search_text", "") or ""),
            "pos": self.feed_list_pos.get(self._feed_pos_key()),
        }

    def feed_undo_switch(self):
        """Z：撤回上一次切社区/切板块（回到切换前那个来源、那个板块、那个位置）。"""
        nav = self.feed_nav
        prev = self.feed_switch_prev
        if nav is None:
            return False
        if not prev:
            self.review_hint("没有可撤回的切换", 1200)
            return False
        self.feed_switch_prev = None
        changed = False
        if prev["source_i"] != self.feed_source_i and self.feed_sources:
            i = max(0, min(len(self.feed_sources) - 1, int(prev["source_i"])))
            self.feed_source_i = i
            self.config["feed_source"] = getattr(self.feed_source(), "key", "")
            changed = True
        q_prev = str(prev.get("query") or "")
        if q_prev != str(getattr(self, "feed_search_text", "") or ""):
            self.feed_search_text = q_prev          # Z 也把"上一次搜索"撤回来
            changed = True
        channel = prev.get("channel") or ""
        if channel and channel != nav.channel:
            nav.channel = channel
            self.config[self.feed_board_key()] = channel
            changed = True
        if not changed:
            return False
        self.feed_error = ""
        self.feed_gen += 1
        nav.reset()
        nav.channel = channel or nav.channel or self.feed_first_channel()
        src = self.feed_source()
        self.feed_restore_pos = prev.get("pos")
        self.render_feed()
        self.update_review_bar()
        self.feed_load("list")
        log_event("社区：撤回到 %s · %s" % (getattr(src, "label", ""), nav.channel))
        return True

    def feed_autoload_more(self, *_args):
        """列表页滚到底（离底 60px 以内）就自动续下一页。

        以前只有"选中项快到底"（`nav.near_end()`，得按 ↓ 挪光标）才续页，用滚轮往下读的话
        永远读不到第二页——真人原话"页面下滑到底了继续加载"。取数在后台线程，
        界面不等；`feed_more_armed` 保证一次到底只发一次，翻页回来后重新武装。"""
        nav = self.feed_nav
        if nav is None or not self.feed_mode or self.feed_busy or not self.feed_more_armed:
            return
        sb = self.text_edit.verticalScrollBar()
        if sb.maximum() <= 0 or sb.value() < sb.maximum() - 60:
            return
        if nav.view == "list":
            if not nav.more:
                return
            self.feed_more_armed = False
            self.feed_load("more")
            return
        # 详情页：先把手里**已经取回来**的评论摆出来（0 请求），手里没有了才去取下一页
        if nav.show_more_comments():
            self.render_feed()
            return
        if nav.c_more:
            self.feed_more_armed = False
            self.feed_load("comments")
            return
        # 顶层评论到头了：这一屏里还有「还有 N 条回复」的楼，就接着取它的子评论。
        # 真人 2026-11-02：「知乎推荐点进去的子评论还是没自动加载」——以前只有按回车/
        # 点那行才会取，滚到底是不动的。
        self.feed_fetch_children_next()

    def feed_more_comments_now(self):
        """详情里"还有，但页面滚不动"时的手动续页入口（按 ↓ 到底了还按）。

        `feed_autoload_more` 认的是"滚动条到底"；页面比一屏还短时永远没有那个事件，
        所以这里不看滚动条，只看"手里还有没有"。
        """
        nav = self.feed_nav
        if nav is None or not self.feed_mode or nav.view != "detail" or self.feed_busy:
            return False
        if nav.show_more_comments():
            self.render_feed()
            return True
        if nav.c_more:
            self.feed_more_armed = False
            self.feed_load("comments")
            return True
        return self.feed_fetch_children_next()

    def feed_move(self, step):
        nav = self.feed_nav
        if nav is None:
            return False
        moved = nav.move_comment(step) if nav.view == "detail" else nav.move(step)
        if not moved:
            if step > 0 and nav.view == "detail":
                # 已经停在最后一条了：还有就接着取（页面比一屏短、滚不动的时候只能靠这个）
                self.feed_more_comments_now()
            elif step > 0 and nav.view == "list" and nav.more:
                # 列表也可能一屏装得下（实测小红书一页 9 条，1200x900 根本不用滚）：
                # 这时滚到底那条路永远触发不了，只能靠键盘再往下一次去接下一页
                self.feed_load("more")
            return False
        self.feed_highlight(ensure=True)
        self.update_review_bar()
        if nav.view == "list":
            self.feed_warm_soon(nav.selected())      # 光标停在哪条，就把哪条先取回来
        if nav.view == "list" and nav.near_end():
            self.feed_load("more")      # 快到底就续下一页（取数在后台，界面不等）
        return True

    def feed_open(self):
        nav = self.feed_nav
        if nav is None:
            return False
        if nav.view == "detail":
            # 详情里回车 = 当前这条是"还有 N 条回复"就摊开（其它条目回车不做事，
            # 免得把正在读的评论折叠掉）
            cur = nav.current_comment()
            if getattr(cur, "more_for", ""):
                return self.feed_toggle_collapse()
            return False
        self._feed_save_pos()           # 进帖之前先把"列表滚到哪"记下来：退出要回原位
        if not nav.open_selected():
            return False
        self.feed_gen += 1                  # 视图换代：还在飞的列表结果不许再盖回来
        self.feed_detail_top = True     # 正文回来时再钉一次顶部（标题先画，正文随后到）
        self.render_feed()              # 先把标题画出来，正文和评论随后台取数回来
        self.feed_scroll_top()          # 换了一屏内容就从最上面读起（不是停在评论那一行）
        self.feed_load("detail")
        return True

    def feed_back(self):
        nav = self.feed_nav
        if nav is None or not nav.back():
            return False
        self.feed_gen += 1                  # 退回列表了，还在飞的详情结果不许把视图又弹回详情
        if getattr(self, "feed_live_timer", None) is not None:
            self.feed_live_timer.stop()     # 回到列表就没有"进行中"这回事了
        self._feed_restore_list()           # 回到点进去时那一行（不是顶上）
        return True

    def feed_question_id(self, post=None):
        """当前详情页是"某个问题的某个回答"时，返回那个问题的 id；否则空串。

        知乎的推荐流里既有问题卡片（id 是数字），也有"某问题的某个回答"（id 是 a…）。
        回答页只该看到**这一个回答**和它的评论；想看这个问题下的其它回答，
        点标题（标题就是问题）进去——所以这里得知道它属于哪个问题。
        """
        nav = self.feed_nav
        if post is None:
            if nav is None or nav.view != "detail":
                return ""
            post = nav.post
        if post is None or post.source != "zhihu":
            return ""
        m = re.search(r"/question/(\d+)", post.url or "")
        if not m:
            return ""
        qid = m.group(1)
        return "" if str(post.id) == qid else qid      # 已经在问题页了，就别再"跳"

    def feed_hover_title(self, pos):
        """鼠标是不是停在详情页标题那一行（只有能跳的时候才认）。"""
        nav = self.feed_nav
        if not self.feed_mode or nav is None or nav.view != "detail":
            return False
        if not self.feed_question_id():
            return False
        try:
            return self.text_edit.cursorForPosition(pos).blockNumber() == 0
        except Exception:
            return False

    def feed_open_question(self):
        """知乎回答页点标题：进这个问题的「全部回答」那一页。

        问题页就是"id 是数字的帖子"：正文是问题说明（接口给不出就空着，不编），
        「评论」那一栏列的是**回答**，每条回答底下再挂它自己的评论——三层都在一页里。
        退格原样回到刚才那个回答（`FeedNav.stack`），不重新取数、也不丢折叠状态。
        """
        nav = self.feed_nav
        qid = self.feed_question_id()
        if nav is None or not qid or nav.view != "detail" or nav.post is None:
            return False
        cur = nav.post
        qp = feed_mod.Post(
            source="zhihu", source_label=cur.source_label or "知乎", channel=cur.channel,
            pid=qid, title=cur.title, url="https://www.zhihu.com/question/%s" % qid,
            score=cur.score, score_label=cur.score_label, comment_label="回答",
        )
        if not nav.open_detail(qp, via="question_from_answer"):
            return False
        self.feed_gen += 1
        self.render_feed()
        self.feed_scroll_top()
        self.feed_load("detail")
        return True

    def _feed_comment_y(self, comment):
        """这条评论的表头在**视口里的高度**（找不到就 None）。"""
        return self._feed_comment_span(comment)[0]

    def _feed_comment_span(self, comment):
        """这条评论**自己那段**（表头 + 正文）在视口里的 (上沿, 下沿)。

        下沿取的是文档里紧跟着它的那条定位文本的高度：展开时是它的第一条回复，
        折着时是「还有 N 条回复」那一行，都没有就是下一楼——三者都正好压在它自己
        那段的下沿上。所以这里说的是"这条评论收在哪儿"，**不含**它下面的回复。

        为什么要下沿：收起的是它下面的回复，人在读的往往就是这条评论的尾巴
        （长评论的顶部早滚出屏幕了）。按顶部定位会把人拽回这条评论的开头——
        真人 2026-10-23 的原话就是「应该定位到该评论的底部,现在是顶部」。
        """
        if comment is None:
            return None, None
        try:
            items = self.feed_item_blocks()
            for i, (obj, _kind, cur) in enumerate(items):
                if obj is not comment:
                    continue
                top = self.text_edit.cursorRect(cur).top()
                if i + 1 < len(items):
                    bot = self.text_edit.cursorRect(items[i + 1][2]).top()
                else:
                    # 最后一楼：文档末尾就是它的下沿（视口坐标 = 文档高 − 当前滚动）
                    try:
                        sb = self.text_edit.verticalScrollBar()
                        bot = (self.text_edit.document().size().height() - sb.value())
                    except Exception:
                        bot = top
                return top, bot
        except Exception:
            return None, None
        return None, None

    def feed_fetch_children_next(self):
        """到底了："就在下面那一楼"的回复还没取全，就接着取一批（一次一批）。

        只挑**最靠下**那一条：新回复接在它底下，正在读的上面不会被动。
        """
        nav = self.feed_nav
        if nav is None or nav.view != "detail" or self._feed_children_busy:
            return False
        node = nav.next_open_children()
        if node is None:
            return False
        return self.feed_fetch_children(node.id)

    def feed_fetch_children(self, cid):
        """把这条评论**还没到手**的回复从站上取回来。

        小红书首页每条评论只给 1 条子评论预览（`sub_comment_count` 却写着 33/19/21），
        剩下的要单独问 `/api/sns/web/v2/comment/sub/page`。这里只取一批（一页几条由来源定），
        接在树上直接摆出来；再按一次回车再取一批。请求走后台线程，
        结果落在 `on_feed_data("children", ...)`。
        """
        nav = self.feed_nav
        src = self.feed_source()
        fn = getattr(src, "children_page", None) if src is not None else None
        if nav is None or nav.view != "detail" or fn is None or self._feed_children_busy:
            return False
        node = nav.comment_by_id(cid)
        if node is None:
            return False
        total = int(getattr(node, "n_replies", 0) or 0)
        if total and len(node.replies) >= total:
            return False                    # 站上那几条全在手上了
        self._feed_children_busy = True
        self.review_hint("取回复…", 800)
        post, gen, tag = nav.post, self.feed_gen, getattr(src, "key", "")
        have = len(node.replies)

        def work():
            try:
                kids, total_n = fn(post, cid, have)
            except Exception as e:
                kids, total_n = [], 0
                log_event("社区：取回复失败（%s）：%s" % (cid, str(e)[:120]))
            try:
                self.feed_data_signal.emit("children", (str(cid), kids, total_n, gen, tag))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()
        return True

    def _on_feed_children(self, payload):
        """子评论回来了：接到树上、摆出来（来源/代次对不上就丢掉）。"""
        self._feed_children_busy = False
        cid, kids, total_n, gen, tag = payload
        nav = self.feed_nav
        src = self.feed_source()
        if (not self.feed_mode or nav is None or nav.view != "detail" or gen != self.feed_gen
                or (tag and tag != (getattr(src, "key", "") if src is not None else ""))):
            return
        got = nav.add_children(cid, kids or [], total_n or 0)
        log_event("社区：这条评论的回复又取回 %d 条" % got)
        if not got:
            try:
                nav.child_done.add(str(cid))     # 这一楼翻到头了：以后别再问
            except Exception:
                pass
            self.review_hint("这条的回复就这些了", 1400)
            return
        self.feed_detail_top = False        # 版面变高也别把屏幕拽回顶部
        self.render_feed()                  # 位置由 render_feed 按像素差保住
        # 光标落在**刚接上的第一条**上：占位行要是正好消失了（这批就是最后几条），
        # 不挪的话高亮会凭空跳到下一条评论，看着像"点了以后跑到别处去了"。
        if kids:
            _ids = [c.id for c, _d, _p in nav.visible_comments()]
            _first = str(kids[0].id)
            if _first in _ids:
                nav.c_index = _ids.index(_first)
                self.feed_highlight()

    def feed_fold(self, whole=False):
        """折起/摊开子评论：`whole=False` 只动这一楼，`whole=True` 整页（只看主楼）。

        折起来 = 这条评论照常读、下面所有回复一起收（占位行自动写「还有 N 条回复 · 点开」，
        点/回车摊开 3 条）；摊开 = 回到折之前摊开的条数，不是回到 3 条。
        光标落在**楼根**上：人在子回复里按 X 收的是整楼，跟着回到楼顶才找得着东西。
        """
        nav = self.feed_nav
        if nav is None or nav.view != "detail":
            return False
        cur = nav.current_comment()
        root = nav.thread_root(cur) if cur is not None else None
        anchor = root if root is not None else cur
        # 下沿必须**折之前**量：折完 `nav` 变了、文档还是旧的，两边对不上——
        # `feed_item_blocks` 是从"现在的 nav"出发去旧文档里找定位文本的，折叠掉的回复
        # 在 needle 表里没了，于是"下一条"直接跳到下一楼，量出来的底边能差出半屏。
        _top_before, bot_before = self._feed_comment_span(anchor)
        if whole:
            n = nav.fold_all()
            doing = "折起"
            if not n:
                n, doing = nav.unfold_all(), "摊开"
        else:
            if root is None:
                return False
            if nav.folded(root):
                n, doing = nav.unfold_thread(root), "摊开"
            else:
                n, doing = nav.fold_thread(root), "折起"
        if not n:
            return False
        log_event("社区：%s %d 楼（%s）" % (doing, n, "整页" if whole else getattr(root, "author", "")))
        vis = nav.visible_comments()
        ids = [c.id for c, _d, _p in vis]
        if root is not None and root.id in ids:
            nav.c_index = ids.index(root.id)
        vh = max(1, self.text_edit.viewport().height())
        # 位置**自己算**，不要 render_feed 那条"保持旧像素位置"的排单：它是
        # `QTimer.singleShot(0, ...)` 事后执行的，会把下面这次定位盖回去——人看到的就是
        # 有时停在原处、有时又跳走（真人报的"定位不受控"）。
        self.feed_restore_pos = 0
        self.render_feed()
        # 重画后滚动条被 setHtml 打回 0，这就是这条评论底部的绝对高度
        _top_zero, bot_zero = self._feed_comment_span(anchor)
        if bot_zero is not None:
            # 定位到**这条评论的底部**（真人 2026-10-23：「点击收起子评论区的时候,应该定位到
            # 该评论的底部,现在是顶部」）：收起的是它下面的回复，该留住的是它自己收在哪儿。
            # 底部本来就在屏幕上（短评论、或人正读到它尾巴上）= 一动不动；底部在视口外
            # （长评论读到一半、或者人已经在回复深处）就把它摆到视口 75% 处——上面是这条
            # 评论的尾段，下面是折起来之后那行「还有 N 条回复」和下一楼。
            keep = (bot_before if (bot_before is not None and 0 <= bot_before <= vh - 40)
                    else int(vh * 0.75))
            try:
                sb = self.text_edit.verticalScrollBar()
                sb.setValue(int(max(sb.minimum(), min(sb.maximum(), bot_zero - keep))))
            except Exception:
                pass
            self.feed_highlight()          # 已经定位好了，不要再 ensure（那会二次滚动）
        else:
            self.feed_highlight(ensure=True)
        return True

    def feed_toggle_collapse(self):
        """折叠/展开当前这条评论，**屏幕上的位置不动**。

        折叠会把这条评论的正文和整棵子回复从文档里拿掉，文档一下子变短；重画之后
        `feed_highlight` 又会把目标拉进可见区（不在 12%~88% 那一段才滚，滚到 25% 处），
        于是人点一下"收起"，整页往上/往下跳一截——真人报的就是这个。
        现在先记下这条评论表头此刻的屏幕高度，重画完再按差值把滚动条挪回去：
        被折叠的那一条留在原地，其余内容在它下面收起/展开。

        例外是**表头已经滚出屏幕上方**（知乎热榜那种长回答，正文好几屏，人点在正文里
        收起它，或者读到一半按 Z）：这时候"留在原地"没有意义——原地早就不在屏幕上了，
        照差值挪等于把人甩到这条后面的内容上。这种情况改成把这条的**顶部**摆到视口顶上，
        收起之后从它的头开始看（真人 2026-10-27：「知乎热榜的长回答，收起时」定位不受控）。
        """
        nav = self.feed_nav
        if nav is None or nav.view != "detail":
            return False
        target = nav.current_comment()
        if getattr(target, "more_for", ""):
            # 这行是"还有 N 条回复"：回车/点击 = 摊开下一批。
            # 手里还有就直接摆（不发请求）；手里没有了（小红书首页只给 1 条预览，
            # 站上还压着几十条）就当场问来源再取一页。
            if nav.show_more_children(target.more_for):
                self.render_feed()
            else:
                self.feed_fetch_children(target.more_for)
            return True
        y_before = self._feed_comment_y(target)
        if not nav.toggle_collapse():
            return False
        # 折叠/展开要**按差值**把这条留在原地（下面那段算术），所以这里明确不要
        # render_feed 的"恢复原像素位置"——两套补偿叠在一起会互相打架。
        self.feed_restore_pos = 0
        self.render_feed()              # 折叠改变了文档结构，只能重画
        y_after = self._feed_comment_y(target)
        if y_before is not None and y_after is not None:
            try:
                sb = self.text_edit.verticalScrollBar()
                if y_before < 0:
                    # 表头在屏幕上方：对准**它自己的顶部**（留 6px 边，别贴着框线）
                    want = 6
                    sb.setValue(int(max(sb.minimum(), min(sb.maximum(),
                                                sb.value() + (y_after - want)))))
                elif y_after != y_before:
                    sb.setValue(int(max(sb.minimum(), min(sb.maximum(),
                                                        sb.value() + (y_after - y_before)))))
            except Exception:
                pass
        return True

    # ------------------------------------------------------------ 搜索

    def feed_can_search(self):
        """这个社区能不能搜：(能?, 不能的话为什么)。"""
        src = self.feed_source()
        if src is None:
            return False, "还没选社区"
        fn = getattr(src, "can_search", None)
        if callable(fn) and not fn():
            return False, (getattr(src, "search_hint", "") or "这个社区没有搜索")
        if not callable(getattr(src, "search", None)):
            return False, (getattr(src, "search_hint", "") or "这个社区没有搜索")
        return True, ""

    def _feed_memo_channel(self, channel):
        """缓存键里"这一栏"怎么写：搜索时用 `q:<词>`，免得和同名栏目撞车。"""
        q = str(getattr(self, "feed_search_text", "") or "")
        return ("q:" + q) if q else (channel or "")

    def _feed_drop_search(self):
        """切社区/切板块时把搜索扔掉（否则新栏目还会按旧词去搜）。"""
        if getattr(self, "feed_search_text", ""):
            self.feed_search_text = ""
        box = getattr(self, "feed_search_box", None)
        if box is not None and box.isVisible():
            box.hide()
            self._feed_focus_back()

    def _feed_focus_back(self):
        """把焦点还给正文：社区页的键都靠窗口的 keyPressEvent，焦点悬空就一个键都不响。"""
        try:
            self.text_edit.setFocus(Qt.OtherFocusReason)
        except Exception:
            pass

    def feed_search_box_make(self):
        """把搜索条建出来（浮在正文上方，第一次按 f 才建）。"""
        if self.feed_search_box is not None:
            return self.feed_search_box
        box = FeedSearchEdit(self.text_edit, on_hide=self._feed_focus_back)
        box.setPlaceholderText("搜索这个社区，回车确认（Esc 收起）")
        box.setClearButtonEnabled(True)
        box.returnPressed.connect(self.feed_search_go)
        self.feed_search_box = box
        return box

    def feed_search_place(self):
        """把搜索条摆在正文顶上（窗口/字号变了也跟着重摆）。"""
        box = self.feed_search_box
        if box is None or not box.isVisible():
            return
        vp = self.text_edit.viewport()
        try:
            th = self.feed_theme()
            color, faint = th["text"], th["faint"]
            size = max(12, int(th["size"]))
            family = th["family"] or "Microsoft YaHei"
        except Exception:
            color, faint, size, family = "#cccccc", "#888888", 14, "Microsoft YaHei"
        w = max(220, min(vp.width() - 24, 460))
        h = max(26, int(round(size * 2.0)))
        box.setGeometry(vp.x() + (vp.width() - w) // 2, vp.y() + 10, w, h)
        box.setStyleSheet(
            "QLineEdit{background:rgba(128,128,128,0.22); color:%s;"
            " border:1px solid %s; border-radius:5px; padding:2px 8px;"
            " font-size:%dpx; font-family:%s;}"
            % (color, faint, size, family))

    def feed_search_open(self):
        """f：在这个社区里搜。没做搜索的来源照实说一句，不弹一个没用的输入框。"""
        if not self.feed_mode or self.feed_nav is None:
            return False
        ok, why = self.feed_can_search()
        if not ok:
            self.review_hint(why, 2800)
            return True                  # 键按了、话说清了：算处理过
        box = self.feed_search_box_make()
        box.setText(str(self.feed_search_text or ""))
        box.show()
        self.feed_search_place()
        box.raise_()
        box.setFocus(Qt.OtherFocusReason)
        box.selectAll()
        return True

    def feed_search_go(self):
        """回车：把输入框里的词交给后台去搜（空词 = 收起，等于退出搜索）。"""
        box = self.feed_search_box
        text = box.text() if box is not None else ""
        if box is not None:
            box.hide()
            self._feed_focus_back()
        text = " ".join(str(text or "").split())
        if not text:
            return self.feed_search_exit()
        return self.feed_search_run(text)

    def feed_search_run(self, text):
        """真去搜：栏目位换成「搜索：词」，列表按它取数（来源自己的 `search()`）。"""
        nav = self.feed_nav
        src = self.feed_source()
        if nav is None or src is None:
            return False
        q = " ".join(str(text or "").split())
        if not q:
            return False
        ok, why = self.feed_can_search()
        if not ok:
            self.review_hint(why, 2800)
            return False
        import feed_sources as _fs
        self._feed_switch_mark("search")
        self.feed_search_text = q
        self.feed_error = ""
        self.feed_gen += 1
        nav.reset()
        nav.channel = _fs.search_channel(q)
        self.feed_restore_pos = 0
        self.render_feed()
        self.update_review_bar()
        self.feed_load("list")
        self.feed_scroll_top()
        log_event("社区：搜索「%s」（%s）" % (q, getattr(src, "label", "")))
        return True

    def feed_search_exit(self):
        """退出搜索：回到这个社区**上次停的那一栏**（不是回到第一栏）。"""
        if not self.feed_search_text:
            return False
        nav = self.feed_nav
        self.feed_search_text = ""
        if nav is None:
            return False
        ch = self.feed_first_channel()
        self.feed_error = ""
        self.feed_gen += 1
        nav.reset()
        nav.channel = ch
        self.feed_restore_pos = 0
        self.render_feed()
        self.update_review_bar()
        self.feed_load("list")
        self.feed_scroll_top()
        log_event("社区：退出搜索，回到 %s" % ch)
        return True

    def feed_reload(self):
        """R：重新拉一次，**这一次不吃缓存**（列表 5 分钟、正文一天，吃缓存等于没刷新）。

        列表和详情都支持；在详情里刷新是重新取这一篇的正文和评论，取回来仍停在详情。
        按下去先给一句反馈，免得人以为键没生效（取数本身在后台线程，几百毫秒到几秒）。
        """
        nav = self.feed_nav
        if nav is None:
            return False
        self.feed_error = ""
        self.feed_gen += 1
        what = "detail" if nav.view == "detail" else "list"
        # 刷新＝从头看：**当场**回到顶部，不等数据回来。
        # 以前这里只发了请求：列表回来 `nav.reset()` 把选中项打回第一条、详情整页重排，
        # 可滚动位置被 render_feed 当成"同一屏重画"保住了——列表于是换了一页内容、
        # 屏幕上还是旧偏移，高亮那条更飘到看不见的地方（真人："刷新的时候应该自动跳到顶部"）。
        # 现在就 setValue(0)：数据回来那次重排抓到 `before=0`，自然也停在顶部，
        # 不用往 feed_restore_pos 里写 0（那个 0 会留给下一次"保持位置"的重画，见 feed_scroll_top）。
        self.feed_scroll_top()
        self.review_hint("刷新中…", 900)
        # 记下刷新前的签名：回来时比一下，"内容没变"和"有新内容"是两件事，
        # 只说"刷新中…"就没了下文的话，人对着没变化的列表会以为键没生效
        # （2026-10-27 真人："不能刷新"——豆瓣讨论精选那一页确实半天不换一条）。
        try:
            self._feed_refresh_sig = self._feed_sig_now()
        except Exception:
            self._feed_refresh_sig = None
        self.feed_load(what, fresh=True)
        log_event("社区：刷新（%s，不吃缓存）" % what)
        return True

    def _feed_refresh_done(self):
        """按 R 那一趟回来了：当场说一句"完成了、变没变"。"""
        sig = getattr(self, "_feed_refresh_sig", None)
        if sig is None:
            return
        self._feed_refresh_sig = None
        stamp = time.strftime("%H:%M:%S")
        try:
            same = self._feed_sig_now() == sig
        except Exception:
            same = False
        self.review_hint("刷新完成 %s（%s）" % (stamp, "内容没变" if same else "有新内容"), 1500)

    def feed_board_key(self):
        """这个来源的"板块/栏目"记在 config 的哪个键上（每个来源各记各的）。

        以前栏目只活在内存里：切来源再切回来就掉回第一栏。NGA 的板块更是"上次看的那个版
        下次还想接着看"，所以按来源分开记（`feed_board_nga` / `feed_board_v2ex` …）。"""
        src = self.feed_source()
        return "feed_board_%s" % getattr(src, "key", "") if src is not None else ""

    def feed_first_channel(self):
        """进来源/切来源时把栏目放到一个**真实存在**的值上。

        顺序是：config 里这个来源上次停的那一栏（还在列表里就用它）→ 第一栏 → "全部"。
        只用第一栏的话，页脚会显示"全部"而这个来源根本没有"全部"这一栏；
        只认 config 的话，来源改了自己的栏目表之后会停在一个不存在的栏目上（两者来源自己说了算，
        见 channels）。"""
        src = self.feed_source()
        if src is None:
            return "全部"
        try:
            chans = list(src.channels() or [])
        except Exception:
            chans = []
        remembered = str(self.config.get(self.feed_board_key()) or "")
        if remembered:
            if remembered in chans:
                return remembered
            # 记住的那一栏不在 channels() 里，但来源自己认（虎扑手填过 slug、NGA 改过版面表）：
            # 照样用它——"上次看的是哪一栏，下次还回哪一栏"比"必须在本表里"更重要。
            check = getattr(src, "accepts_channel", None)
            if callable(check):
                try:
                    if check(remembered):
                        # 来源可以把老名字归一化成现在的栏目（虎扑把"文字直播/数据统计"
                        # 两栏合成了一栏「NBA 赛程」）——直接返回旧名字，页脚会写着旧栏目
                        # 却显示另一栏的帖子。
                        norm = getattr(src, "normalize_channel", None)
                        if callable(norm):
                            try:
                                return norm(remembered)
                            except Exception:
                                pass
                        return remembered
                except Exception:
                    pass
        return chans[0] if chans else "全部"

    def feed_cycle_source(self, step):
        """`[` `]` 切来源：全部来源（混流）→ IT之家 → V2EX → linux.do → 知乎 → 离线示例。

        批次 B 之后"来源"才真的成了可切的一维：默认落在混流上（真人要的是"一个窗口看所有站"），
        想只看某一个站就按 `]`；栏目是来源内部的再一层，用 `,` `.` 切（见 feed_cycle_channel）。
        键位不好记，所以右键菜单里也有同名的两项（见 build_feed_menu）。"""
        if not self.feed_sources:
            return False
        if len(self.feed_sources) <= 1:
            self.review_hint("只有一个社区可切", 1200)
            return False
        self._feed_drop_search()
        self._feed_switch_mark("source")
        n = len(self.feed_sources)
        self.feed_source_i = (self.feed_source_i + step) % n
        src = self.feed_source()
        self.config["feed_source"] = getattr(src, "key", "")     # 记 key，别记对象
        self.feed_error = ""
        self.feed_gen += 1
        self.feed_nav.reset()               # 换来源就回列表页：详情是上一家的帖子，留着没意义
        self.feed_nav.channel = self.feed_first_channel()
        self.update_review_bar()
        self.feed_load("list")
        self.feed_scroll_top()
        log_event(f"社区：切到来源 {getattr(src, 'label', '')}")
        return True

    def feed_goto_source(self, index):
        """直接跳到第 index 个来源（右键菜单用）。"""
        if not self.feed_sources:
            return False
        index = max(0, min(len(self.feed_sources) - 1, int(index)))
        if index == self.feed_source_i:
            return False
        return self.feed_cycle_source(index - self.feed_source_i)

    def feed_cycle_channel(self, step):
        """`,` `.` 切栏目（来源内的"热榜/最新"这类，位置相当于 Reddit 的 subreddit）。

        栏目列表完全由来源声明；只有一个栏目时按了没反应——那是正常的，不是坏了。
        换过的栏目按来源记进 config（见 feed_board_key）。"""
        src = self.feed_source()
        if src is None:
            return False
        try:
            channels = list(src.channels() or []) or ["全部"]
        except Exception:
            channels = ["全部"]
        if len(channels) <= 1:
            self.review_hint("这个社区只有一栏（全部）", 1500)
            return False
        self._feed_drop_search()
        self._feed_switch_mark("channel")
        try:
            i = channels.index(self.feed_nav.channel)
        except ValueError:
            # 当前这一栏不在表里（手填的 slug / 记忆里老名字）：就从它接着往后走
            channels = [self.feed_nav.channel] + channels
            i = 0
        self.feed_nav.channel = channels[(i + step) % len(channels)]
        self.config[self.feed_board_key()] = self.feed_nav.channel
        self.feed_gen += 1
        self.feed_nav.reset()
        self.update_review_bar()
        self.feed_load("list")
        self.feed_scroll_top()
        return True

    def feed_goto_channel(self, channel):
        """直接跳到某个栏目/板块（右键菜单、板块选择器用）。"""
        src = self.feed_source()
        nav = self.feed_nav
        if src is None or nav is None:
            return False
        channel = str(channel or "")
        if not channel or channel == nav.channel:
            return False
        self._feed_drop_search()
        self._feed_switch_mark("channel")
        self.feed_nav.channel = channel
        self.config[self.feed_board_key()] = channel
        self.feed_error = ""
        self.feed_gen += 1
        nav.reset()
        # 立刻按新栏目重画一遍（标题+空壳），再去后台取数：以前是先取数、回来了才重画，
        # 中间那几秒屏幕上还是**上一个板块**的内容，人看到的就是"换了板块没刷新"。
        self.render_feed()
        self.update_review_bar()
        self.feed_load("list")
        self.feed_scroll_top()
        log_event(f"社区：切到栏目 {channel}")
        return True

    def feed_load_boards(self):
        """后台拉当前来源的**全量板块表**（只有 NGA 有这么多；别的来源本来就一栏两栏）。

        放在后台是因为它要联网；回来之后弹一个可搜索的列表（见 feed_board_picker）。"""
        src = self.feed_source()
        if src is None or not hasattr(src, "boards") or self.feed_busy:
            return False
        self.feed_busy = True
        self.feed_board_pending = True
        self.feed_boards_tried.add(getattr(src, "key", ""))   # 试过一次就不再自动重试

        def work():
            try:
                self.feed_data_signal.emit("boards", (src.boards(), self.feed_gen,
                                                      getattr(src, "key", "")))
            except Exception as e:
                self.feed_data_signal.emit("error", (str(e), self.feed_gen, getattr(src, "key", "")))

        threading.Thread(target=work, daemon=True).start()
        self.review_hint("正在拉板块列表…", 1200)
        return True

    def feed_board_picker(self):
        """板块选择器：**可搜索**的列表（NGA 有 661 个板块，菜单里放不下）。

        用 Qt 自己的可编辑下拉框：点开就能打字筛，回车选中。选完立刻换栏目并重新取数。"""
        src = self.feed_source()
        if src is None or self.feed_nav is None:
            return False
        if (hasattr(src, "boards") and not getattr(src, "_boards", None)
                and getattr(src, "key", "") not in self.feed_boards_tried):
            # 全量表还没拉过：**绝不能在界面线程里拉**（NGA 那一下要几秒，界面会僵住）。
            # 交给后台，回来再弹选择器（见 feed_load_boards / on_feed_data）。
            return self.feed_load_boards()
        try:
            boards = list(src.boards() or [])
        except Exception:
            boards = []
        if not boards:
            # 没有 boards()（IT之家/知乎/微博/V2EX/linux.do 都是"只有栏目"）：
            # 它的 channels() 就是能切的那几栏，别一口咬定"没有板块"
            try:
                boards = [{"label": ch, "fid": "", "group": ""}
                          for ch in (src.channels() or [])]
            except Exception:
                boards = []
        if not boards:
            self.review_hint("这个来源没有板块列表", 1500)
            return False
        labels = []
        for b in boards:
            group = str(b.get("group") or "").strip()
            heat = str(b.get("heat") or "").strip()
            bits = [x for x in (group, b["label"], heat) if x]
            labels.append(" · ".join(bits))
        cur = 0
        for i, b in enumerate(boards):
            if b["label"] == self.feed_nav.channel:
                cur = i
                break
        title = ("%s · 换板块（共 %d 个，打字筛；也可以直接填 slug，比如 vote）"
                 % (self.feed_source_label(), len(boards)))
        # editable=True：表里搜不到时，可以直接填一个 slug（虎扑那种 /vote、/bxj 的）
        pick, ok = QInputDialog.getItem(self, title, "板块：", labels, cur, True)
        if not ok or not pick:
            return False
        pick = str(pick).strip()
        if pick in labels:
            return self.feed_goto_channel(boards[labels.index(pick)]["label"])
        check = getattr(src, "accepts_channel", None)
        if pick and (not callable(check) or check(pick)):
            return self.feed_goto_channel(pick)
        self.review_hint("这个来源没有「%s」这个板块" % pick[:14], 1800)
        return False

    def feed_source_picker(self):
        """社区（来源）选择器：一个可搜索的列表，选完立刻切过去。"""
        if not self.feed_sources:
            return False
        labels = [getattr(s, "label", "") or getattr(s, "key", "") for s in self.feed_sources]
        cur = max(0, min(len(labels) - 1, self.feed_source_i))
        pick, ok = QInputDialog.getItem(self, "换社区（来源）", "社区：", labels, cur, False)
        if not ok or not pick:
            return False
        return self.feed_goto_source(labels.index(pick))

    def feed_open_original(self):
        """用系统浏览器打开原帖。第一轮**只读**：不发帖、不点赞、不转发（写操作风险最高）。"""
        nav = self.feed_nav
        if nav is None:
            return False
        post = nav.post if nav.view == "detail" else nav.selected()
        url = (post.url if post is not None else "") or ""
        if not url:
            return False
        try:
            os.startfile(url)           # Windows：交给默认浏览器
            log_event(f"社区：打开原帖 {url}")
        except Exception as e:
            log_event(f"社区：打开原帖失败 {e}")
        return False                    # 窗口内容没变，不需要重画

    def on_feed_key(self, key, shift=False):
        """社区页的窗口内按键（和卡片页同一套机制：只在窗口是活动窗口时响应）。

        翻页键留给滚动——社区流是长文档，滚动比"整屏翻"更合用；书页那套切页逻辑不掺和。"""
        nav = self.feed_nav
        if nav is None:
            return False
        if key in (Qt.Key_J, Qt.Key_Down):
            self.feed_move(1)
            return True
        if key in (Qt.Key_K, Qt.Key_Up):
            self.feed_move(-1)
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.feed_open()
            return True
        if key == Qt.Key_Backspace:
            self.feed_back()
            return True
        if key == Qt.Key_Escape:
            if self.feed_search_box is not None and self.feed_search_box.isVisible():
                self.feed_search_box.hide()
                self._feed_focus_back()
                return True
            # 详情里先退一层：来的时候那一页可能是**搜索结果**，Esc 该退回搜索结果，
            # 不是把搜索一起退掉（真人 2026-11-02："我搜索，点击进入，esc退出，退回的
            # 应该是搜索结果页，而不是直接退回了社区页"）。再按一次才退出搜索。
            if nav.view == "detail":
                if self._feed_from_answer():
                    # 知乎：回答 → 点标题进问题 这一层，Esc 直接回主页（不先退回那个回答）
                    self.feed_home()
                else:
                    self.feed_back()
                return True
            if self.feed_search_text:
                return self.feed_search_exit()
            return False                # 不在详情里就不抢 Esc（老板键可能就挂在它上面）
        if key == Qt.Key_Z:
            # Z：详情里 = 回主页；列表里 = 撤回上一次切社区/切板块
            if nav.view == "detail":
                return self.feed_home()
            return self.feed_undo_switch()
        _lk = (self.config.get("lowkey_key", "e") or "").strip().lower()
        if len(_lk) == 1 and key == ord(_lk.upper()):
            # 无图 ↔ 有图：单键（默认 e）只在这个窗口里生效，所以放在页面键里处理。
            # 挂成全局钩子的话，在任何程序里打出这个字母都会翻一次图。
            self.toggle_lowkey()
            return True
        if key == Qt.Key_X:
            # X = 折起/摊开**这一楼**的回复（评论本身照读）；Shift+X = 整页只看主楼。
            # 真人 2026-10-23："希望能够有快速收起子评论的交互"
            return self.feed_fold(whole=bool(shift))
        if key == Qt.Key_B:
            # B：直接到评论区顶部（正文再长也不用一段段滚）——原来是 E，E 让给无图开关了
            return self.feed_scroll_comments_top()
        if key == Qt.Key_BracketLeft:
            self.feed_cycle_source(-1)
            return True
        if key == Qt.Key_BracketRight:
            self.feed_cycle_source(1)
            return True
        if key == Qt.Key_Comma:
            self.feed_cycle_channel(-1)
            return True
        if key == Qt.Key_Period:
            self.feed_cycle_channel(1)
            return True
        if key == Qt.Key_R:
            self.feed_reload()
            return True
        if key == Qt.Key_O:
            self.feed_open_original()
            return True
        if key == Qt.Key_T:
            # T：这一场在文字直播和数据统计之间切（只有赛程那种页面才有）
            if self.feed_toggle_view():
                return True
        if key == Qt.Key_C:
            # C = **直接**切到下一个社区（不弹窗、不用确认）；Z 撤回。
            # 想挑某一个再走右键菜单里的"选择社区…"（见 build_feed_menu）
            return self.feed_cycle_source(1)
        if key == Qt.Key_V:
            # V = 直接切到下一个板块（来源内的栏目），Z 撤回
            return self.feed_cycle_channel(1)
        if key == Qt.Key_D:
            # D = 上一个社区：C 的反向（真人："d 上一个社区"），Z 同样能撤回
            return self.feed_cycle_source(-1)
        if key == Qt.Key_F:
            # f = 搜索（真人 2026-11-02：「给各个社区加上搜索，f键输入，回车确认」）。
            # 上一个板块原来占着 f，挪到 Shift+F（V 的反向还是它在管）。
            if shift:
                return self.feed_cycle_channel(-1)
            return self.feed_search_open()
        if key in (Qt.Key_Left, Qt.Key_Right):
            # 列多的表：左右箭头左右滑（横条不显示，只有这两个键和滚轮）
            step = self._feed_hstep()
            if self._feed_hslide(-step if key == Qt.Key_Left else step):
                return True
        sb = self.text_edit.verticalScrollBar()
        page = max(1, self.text_edit.viewport().height())
        if key in (Qt.Key_Space, Qt.Key_PageDown):
            sb.setValue(min(sb.maximum(), sb.value() + page))
            return True
        if key == Qt.Key_PageUp:
            sb.setValue(max(sb.minimum(), sb.value() - page))
            return True
        if key == Qt.Key_Home:
            sb.setValue(sb.minimum())
            return True
        if key == Qt.Key_End:
            sb.setValue(sb.maximum())
            return True
        return False

    def toggle_feed_mode(self):
        if self.feed_mode:
            self.exit_feed_mode(reason="hotkey")
        else:
            self.enter_feed_mode()

    def enter_feed_mode(self):
        """切到社区统一流。进之前先把卡片/安全文档收掉（三个内容页互斥），
        书的状态拍快照——退出后原位回书，一个字节的阅读进度都不写。"""
        if self.feed_mode:
            return
        if not FEED_OK or self.feed_nav is None:
            log_event(FEED_IMPORT_HINT or "社区统一流不可用")
            return
        if self.review_mode:
            self.exit_review_mode(reason="feed")
        if self.safe_mode:
            self.exit_safe_mode()
        self.feed_snapshot = self.snapshot_book_state()
        self.dismiss_action_panel(cancelled=True)
        self.feed_mode = True
        self.feed_error = ""
        self.feed_gen += 1
        self.feed_nav.reset()
        self.feed_nav.channel = self.feed_first_channel()   # 栏目落在来源真的有的那一栏上
        self.update_review_bar()
        self.apply_style()              # 先刷样式：别让文字停在别的页面留下的透明态
        self.text_edit.setExtraSelections([])
        self.feed_restore_pos = self.feed_list_pos.get(self._feed_pos_key()) or 0
        self.render_feed()              # 先落一个空壳，正文随后台取数回来
        self.feed_load("list")
        self.update_tray_tooltip()
        log_event("社区统一流：已进入")

    def exit_feed_mode(self, reason=""):
        if not self.feed_mode:
            return
        self._feed_save_pos()           # 下次进来还坐在这儿
        self.feed_mode = False
        if getattr(self, "feed_live_timer", None) is not None:
            self.feed_live_timer.stop()     # 出了社区页就别再问直播了
        snap = self.feed_snapshot
        self.feed_snapshot = None
        self.text_edit.setExtraSelections([])
        if snap:
            # 书页按快照原样回来；**不写阅读进度**（社区页上的坐标不是书的位置）
            self.restore_book_state(snap, write_progress=False)
        # 兜一层：社区页那套字体是**控件级**的（`setFont` 会连文档默认字体一起换），所以退出时
        # 把控件字体和**文档默认字体**都按阅读设置再钉一次。只靠 restore_book_state 里的
        # apply_style 不够稳：退出之后还有几条会重渲染书页的路（本地书重排、变色龙定时器、
        # 设置窗口刷样式、鼠标进出幽灵态）——它们要是拿社区页的字体去铺书页，就是真人反馈的
        # "退出 CAF 之后正文的字体变了"。配置是权威值，这里照它钉，不看上一刻控件里是什么。
        # 2026-10-19：钉的范围扩到**每个字符的 charFormat**（见 `_pin_book_font` 的说明）。
        self._pin_book_font("退出社区页")
        self.update_review_bar()
        self.update_tray_tooltip()
        log_event(f"社区统一流：已退出（{reason or '未说明'}）")

    def anki_client(self):
        """惰性建 AnkiConnect 客户端：不进背诵就完全不碰 Anki。"""
        if self.review_client is None:
            if not ANKI_CLIENT_OK:
                raise AnkiUnavailable(INSTALL_HINT)
            key = (self.config.get("anki_api_key") or "").strip() or None
            self.review_client = AnkiClient(api_key=key)
        return self.review_client

    # --- 后台执行（界面绝不等待 AnkiConnect）---

    def anki_worker_thread(self):
        if self.anki_worker is None:
            self.anki_worker = AnkiWorker(self)
            self.anki_worker.done.connect(self.on_anki_done)
            self.anki_worker.failed.connect(self.on_anki_failed)
            self.anki_worker.start()
        return self.anki_worker

    def anki_call(self, fn, on_ok=None, on_err=None, key=None):
        """把一次 AnkiConnect 调用丢给后台线程；同一个 key 没跑完就不再排第二个。

        去重很要紧：Anki 一忙（同步中）对账会一次比一次慢，不去重就会堆一队 60ms 的调用，
        界面反而更卡。评分用 key='grade'，所以连按两下也不会答两张卡。
        """
        if key and key in self.anki_inflight:
            return False
        self.anki_task_seq += 1
        task_id = self.anki_task_seq
        if key:
            self.anki_inflight.add(key)
        self.anki_tasks[task_id] = {"ok": on_ok, "err": on_err, "key": key}
        self.anki_worker_thread().submit(task_id, fn)
        return True

    def _finish_anki_task(self, task_id):
        task = self.anki_tasks.pop(task_id, None)
        if task and task.get("key"):
            self.anki_inflight.discard(task["key"])
        return task

    def on_anki_done(self, task_id, result):
        task = self._finish_anki_task(task_id)
        if not task or not task.get("ok"):
            return
        try:
            task["ok"](result)
        except Exception as e:
            log_event(f"Anki 回调异常：{type(e).__name__}")

    def on_anki_failed(self, task_id, exc):
        task = self._finish_anki_task(task_id)
        if not task or not task.get("err"):
            log_event(f"Anki 调用失败：{type(exc).__name__}")
            return
        try:
            task["err"](exc)
        except Exception as e:
            log_event(f"Anki 错误回调异常：{type(e).__name__}")

    def stop_anki_worker(self):
        if self.anki_worker is not None:
            try:
                self.anki_worker.stop()
                self.anki_worker.wait(1500)
            except Exception:
                pass
            self.anki_worker = None

    def shutdown_anki(self):
        """退出程序前的收尾：把 Anki 从"复习器 + 藏起来的窗口"里放出来，再停后台线程。

        顺序要紧：`exit_review_mode` 里的离开/还原是异步排队的，紧接着就停线程会把那个任务
        丢掉，Anki 窗口就会一直留在藏起来的状态（任务栏里找不着、Alt+Tab 也没有）。
        这里同步兜一次，然后才停线程——否则 QThread 还在跑就被析构，PyQt 会直接崩。
        """
        if self.review_client is not None:
            try:
                self.review_client.leave_review()
            except Exception:
                pass
            try:
                self.review_client.reveal_anki()   # 还原也不激活：绝不把 Anki 亮到最前面
                self.forget_anki_concealed()
            except Exception:
                pass
        self.stop_anki_worker()

    def forget_anki_concealed(self):
        """清掉"我们把 Anki 窗口藏起来了"的落盘标记（确认已经放出来时调）。"""
        if self.config.pop("anki_concealed_by_us", None) is not None:
            try:
                self.save_config()
            except Exception:
                pass

    def recover_anki_window(self):
        """启动时的窗口体检：上次进程要是被强杀的，Anki 可能还停在我们藏起来的状态。

        有落盘标记就**显示**它；没标记只做位置体检（整个落在屏幕外才搬回来），
        免得把人自己最小化的 Anki 无端弹出来。
        """
        try:
            client = self.anki_client()
            if self.config.get("anki_concealed_by_us"):
                log_event("上次没来得及还原 Anki 窗口，启动补一次")
                client.ensure_anki_visible()
                self.forget_anki_concealed()
            else:
                hwnd = client.anki_hwnd()
                if hwnd and client.ensure_on_screen(hwnd):
                    log_event("Anki 窗口在屏幕外，已搬回主屏")
        except Exception as e:
            log_event(f"Anki 窗口体检失败: {type(e).__name__}")

    def rescue_anki_window(self):
        """托盘手动兜底：把 Anki 窗口从"被藏着 / 最小化 / 屏幕外"救回来。"""
        try:
            client = self.anki_client()
            client.ensure_anki_visible(activate=True)
            self.forget_anki_concealed()
            log_event("手动叫回 Anki 窗口")
        except Exception as e:
            log_event(f"叫回 Anki 窗口失败: {type(e).__name__}: {e}")


    def review_status_text(self):
        """状态文案：牌组 · 待复习 N（Anki 每日上限口径） · 今日已复习 M · 本次 K。"""
        s = self.review_session or {}
        parts = [str(s.get("deck", "?"))]
        if s.get("remaining") is not None:
            parts.append(f"待复习 {s['remaining']}")
        if s.get("reviewed_today") is not None:
            parts.append(f"今日已复习 {s['reviewed_today']}")
        if s.get("counted"):
            parts.append(f"本次 {s['counted']}")
        return " · ".join(parts)

    def review_hint(self, text, ms=1800):
        """提示只走浮动气泡：绝不往正文里写一个字（写正文会毁掉翻页测量，也会盖掉卡片）。"""
        try:
            QToolTip.showText(self.mapToGlobal(QPoint(self.width() // 2, 8)), text, self,
                              QRect(0, 0, 1, 1), ms)
        except Exception:
            pass

    @staticmethod
    def review_err_text(e):
        """错误文案只留动作名与异常类型——**卡片正文/答案/音频名绝不进日志与提示**。"""
        return type(e).__name__

    def enter_review_mode(self, deck=None):
        """进隐形背诵。真正的 Anki 往返全丢给后台线程——实测那一串（连 Anki + 开牌组 +
        取卡 + 取计数 + 取媒体目录）要 0.7 秒，放主线程就是"按下去先僵一下"。"""
        if self.review_mode or self.review_entering:
            return True
        deck = (deck or self.config.get("anki_deck") or "").strip()
        if not deck:
            # 第一次用还没选牌组：把设置打开（那里有牌组列表，能直接读 Anki 的实际牌组）
            self.review_hint("还没选牌组：在设置里挑一个（可以点「列出牌组…」）", 4000)
            QTimer.singleShot(0, self.open_settings)
            return False
        try:
            client = self.anki_client()        # 只建对象，没有网络往返，秒回
        except AnkiError as e:
            self.review_hint(INSTALL_HINT, 6000)
            log_event(f"进背诵失败：{self.review_err_text(e)}")
            return False
        # 偷瞄中按背诵键（或从托盘进）：**保持偷瞄**，只把内容换成卡片——可见层与内容层正交。
        # 钩子继续装着，从卡片铺好的那一刻起它会全局捕获卡片交互键（可以不聚焦窗口地背）。
        if self.safe_mode:
            self.exit_safe_mode()              # 从安全文档进来：先把真书放回来，再拍快照
        if self.feed_mode:
            self.exit_feed_mode(reason="review")   # 从社区页进来：同上，内容页互斥
        self.review_entering = True
        self.review_hint(f"正在打开牌组「{deck}」…", 1500)

        def job():
            client.ping()
            client.start_review(deck)
            return {"card": client.current_card(),
                    "stats": client.deck_stats([deck]),
                    "reviewed": client.reviewed_today(),
                    "media": client.media_dir() or ""}

        self.anki_call(job, on_ok=lambda r, d=deck: self.finish_enter_review(d, r),
                       on_err=self.fail_enter_review, key="enter")
        return True

    def fail_enter_review(self, exc):
        self.review_entering = False
        if isinstance(exc, AnkiUnavailable):
            self.review_hint(INSTALL_HINT, 6000)
        elif isinstance(exc, AnkiBusy):
            self.review_hint("Anki 正在同步/忙，稍等一下再按一次", 4000)
        else:
            self.review_hint(f"进背诵失败：{self.review_err_text(exc)}", 4000)
        log_event(f"进背诵失败：{self.review_err_text(exc)}")

    def finish_enter_review(self, deck, r):
        """后台已经把牌组打开好了：切内容、装钩子、铺第一张卡（这一段没有任何网络往返）。"""
        self.review_entering = False
        if self.review_mode:
            return
        self.review_media_dir = r.get("media") or ""
        self.review_poll_tick = 0
        self.dismiss_action_panel(cancelled=True)
        self.review_snapshot = self.snapshot_book_state()
        self.review_session = {"deck": deck, "card": None, "card_id": None, "shown": False,
                               "counted": 0, "remaining": None, "reviewed_today": None,
                               "sounds": [], "busy_retries": 0}
        self.review_mode = True
        # 借用本地渲染管线：字体/字号/行距/页边距/缩进全部沿用，卡片看起来就是这份文档。
        # local_full_text 故意留空 —— "进度跟着视线走"、翻页、划线会因此自动闭嘴
        # （displayed_is_local_page 返回 False），不必到处打补丁。
        self.is_local_mode = True
        self.local_file_path = ""
        self.local_full_text = ""
        self.local_start_index = 0
        self.local_page_history = []
        self.local_chapters = []
        self.local_heading_offsets = set()
        self.displaying_local_text = True
        self.ghost_veiled = False
        self.apply_style()
        if not self.isVisible():
            self.show()                    # WA_ShowWithoutActivating：不抢工作窗口的焦点
        self.raise_()
        self.ensure_on_screen()
        self.review_timer.start()          # 卡片交互键全在窗口内（keyPressEvent），不装任何钩子
        if self.config.get("anki_conceal", True):
            try:
                if self.anki_client().conceal_anki():   # 纯 win32 调用，不排 Anki 的队
                    # 落盘标记：这个进程要是被任务管理器/崩溃干掉，下次启动还知道要把它放出来
                    self.config["anki_concealed_by_us"] = True
                    self.save_config()
            except Exception:
                pass
        self.apply_counts(r.get("stats"), r.get("reviewed"))
        self.review_load_card(r.get("card"))
        log_event(f"隐形背诵：已进入（牌组 {deck}）")

    def apply_review_bar_style(self):
        """页脚的字号/颜色跟着阅读设置走：字号贴近正文（约 1.15 倍换算，不再是小一号的 11px），
        不透明度 0.92。

        **整条页脚不设底色、也没有按钮**（真人反馈："这个区块不要用背景色，太显眼"、
        "不用按钮，有有效信息就行"）——它就是正文下面两行淡字，压在那里不该看出来是个面板。
        """
        size = self.review_bar_font_px()
        color = QColor(200, 200, 200)
        try:
            base = QColor(str(self.config.get("text_color") or ""))
            if base.isValid():
                color = base
        except Exception:
            pass
        r, g, b = color.red(), color.green(), color.blue()
        c = f"rgba({r},{g},{b},235)"
        self.review_bar.setStyleSheet(
            f"QWidget#reviewBar {{ background: transparent; }}"
            f"QLabel {{ color: {c}; font-size: {size}px; background: transparent; }}")

    def update_review_bar(self):
        """页脚内容：还剩多少（新/学/复 + 今日已/本次）+ 四个评分键各自的后果。

        后果那行来自 Anki 的 `nextReviews`（"重来 <10 分 / 良好 3 天"），也就是**按下去
        会对这张卡产生什么**——这是整块页脚存在的理由。学习步/FSRS 下按钮可能只有 2 个。
        """
        if not hasattr(self, "review_bar"):
            return
        if self.feed_mode:
            # 社区页复用同一条页脚：给的是状态（第几条 / 评论多少 / 还有没有下一页），
            # 照样没有按钮、没有键位提示——真人给页脚定的两条规矩原样沿用。
            visible = True
        else:
            visible = bool(self.review_mode and not self.safe_mode)
        if not self.config.get("show_bar", True):
            visible = False          # 设置里关掉了底部信息栏：页面只剩正文
        self.review_bar.setVisible(visible)
        if not visible:
            return
        self.apply_review_bar_style()
        self.fill_review_bar()

    def review_bar_font_px(self):
        """页脚实际用的字号（px）——`apply_review_bar_style` 的那条换算，只此一处定义。"""
        return max(13, int(round(int(self.config.get("font_size", 14)) * 1.15)))

    def _review_bar_metrics(self):
        """按**页脚真实字号**量文字宽度。

        不能用 `review_bar.fontMetrics()`：那是页脚控件自己的默认字体（约 12px），
        而按钮上的字是样式表给的 16px——量出来偏小，判"够宽"于是永远不触发紧凑模式（踩过）。
        """
        font = QFont(resolve_font_family(self.config.get("font_family", "Microsoft YaHei")))
        font.setPixelSize(self.review_bar_font_px())
        return QFontMetrics(font)

    def fill_review_bar(self):
        """页脚的文字：学习计划 + 每个评分键按下去会变成什么。**没有按钮、没有操作提示。**

        真人两条原话定死了这块长什么样：
          - "重来困难下一次就多的信息消失了，这个很重要" → 间隔信息一个字都不能省；
          - "不用按钮，有有效信息就行" + "不用操作提示，只要必要的信息" → 不做按钮、不写提示。

        折行自己算（不交给 QLabel 的 wordWrap：那会在"1 重来"和"<1 分"中间断开）：
        每行按页脚真实字号量宽度，放不下就换行，所以页脚高度严格等于行数——没有空行、
        没有固定高度。窗口宽度变了只要重跑这里（`repage_after_resize` 会调）。
        """
        if not hasattr(self, "review_bar") or not self.review_bar.isVisible():
            return
        if self.feed_mode:
            # 社区页那一行：只有状态，没有按钮/提示（内容由 feed.status_text 统一给）
            self.review_info_label.setText(self.feed_status_text())
            return
        s = self.review_session or {}
        card = s.get("card") or {}
        buttons = list(card.get("buttons") or [1, 2, 3, 4])
        times = list(card.get("nextReviews") or [])
        labels = REVIEW_BUTTON_LABELS.get(len(buttons))
        if labels is None:
            labels = ["重来", "困难", "良好", "容易"][:len(buttons)]
        fm = self._review_bar_metrics()
        avail = max(120, self.width() - 20)
        # 一、还剩多少（Anki 的每日上限口径）
        head = ""
        if s.get("new_count") is not None:
            head = f"新 {s.get('new_count')} · 学 {s.get('learn_count')} · 复 {s.get('review_count')}"
            if s.get("reviewed_today") is not None:
                head += f"　今日已 {s['reviewed_today']}"
            if s.get("counted"):
                head += f" · 本次 {s['counted']}"
        # 二、四个评分键各自的后果（Anki 的 nextReviews，U+2066/U+2069 已剔掉）
        entries = []
        for i in range(len(buttons)):
            name = labels[i] if i < len(labels) else str(buttons[i])
            when = REVIEW_TEXT_JUNK.sub("", str(times[i])) if i < len(times) else ""
            entries.append(f"{buttons[i]} {name}" + (f" {when}" if when else ""))
        lines = []
        items = ([head] if head else []) + entries
        cur = ""
        for item in items:
            cand = f"{cur}　{item}" if cur else item
            if cur and fm.horizontalAdvance(cand) > avail:
                lines.append(cur)
                cur = item
            else:
                cur = cand
        if cur:
            lines.append(cur)
        self.review_info_label.setText("\n".join(lines))

    def apply_counts(self, stats, reviewed):
        """把 Anki 给的计数装进会话（数据都由后台线程取来，这里一次网都不连）。

        计数一律用 Anki 口径：`getDeckStats` 已经把每日上限算进去了，
        `getNumCardsReviewedToday` 是 Anki 自己记的"今日已复习"。
        """
        s = self.review_session
        if not s:
            return
        if isinstance(stats, dict):
            info = stats.get(s.get("deck")) or {}
            if info:
                s["new_count"] = int(info.get("new", 0))
                s["learn_count"] = int(info.get("learn", 0))
                s["review_count"] = int(info.get("review", 0))
                s["remaining"] = s["new_count"] + s["learn_count"] + s["review_count"]
        if reviewed is not None:
            s["reviewed_today"] = int(reviewed)
        self.update_review_bar()
        self.update_tray_tooltip()

    def review_load_card(self, card):
        """换一张卡：只渲染**正面**；计时交给后台线程（一个 60ms 的调用不该卡住换卡）。"""
        s = self.review_session
        if not s:
            return
        if not card:
            s["card"] = None
            s["card_id"] = None
            s["shown"] = False
            self.review_render_placeholder("这个牌组今天已经清完了")
            self.update_review_bar()
            self.update_tray_tooltip()
            return
        s["card"] = card
        s["card_id"] = card.get("cardId")
        s["shown"] = False                 # 翻面状态自己记：Anki 的 answer 翻面前就渲染好了
        self.render_card()
        client = self.anki_client() if ANKI_CLIENT_OK else None
        if client is not None:
            self.anki_call(lambda: client.start_card_timer(), key="timer")   # 让它自己回去，不等
        self.update_review_bar()
        self.update_tray_tooltip()

    def review_render_placeholder(self, text):
        """没卡/出错时的占位：也要像一份文档的正文，不能给一张空白页。"""
        s = self.review_session
        if s is not None:
            s["seq"] = int(s.get("seq", 0)) + 1
        self.text_edit.document().setDefaultStyleSheet("")
        self.text_edit.setHtml(f'<div style="color:#999999;">{text}</div>')
        self.apply_card_style()

    def render_card(self, show_answer=None):
        """把当前这张卡渲染进正文区。

        **只渲染该显示的那一面**：实测 `guiCurrentCard` 的 `answer` 在没翻面时就已经渲染好了，
        拿它当"翻面了没"会直接把答案亮在正面——伪装当场报废。
        """
        if self.safe_mode:
            return      # 安全文档正盖在上面：不许重渲卡片，否则那张假周报会被卡片顶掉
        s = self.review_session or {}
        card = s.get("card")
        if not card:
            return
        # 屏幕版本号：每真正换一次内容就 +1。后台调用（对账/翻面/撤销）拿它当校验——
        # 发出去之后屏幕若已经换过卡，那趟结果就是**旧快照**，照它渲染会把新卡盖回去。
        s["seq"] = int(s.get("seq", 0)) + 1
        show = bool(s.get("shown", False)) if show_answer is None else bool(show_answer)
        raw = card.get("answer") if show else card.get("question")
        html, sounds = simplify_anki_html(raw)
        s["sounds"] = sounds
        doc = self.text_edit.document()
        doc.setDefaultStyleSheet(filter_anki_css(card.get("css")))
        media = self.review_media_dir or ""      # 进牌组时缓存好的，换卡不再连 Anki
        base = QUrl.fromLocalFile(str(media) + os.sep) if media else None
        if base is not None:
            doc.setBaseUrl(base)
        self.text_edit.setHtml(html or "(这张卡没有内容)")
        if base is not None:
            doc.setBaseUrl(base)           # setHtml 之后再钉一次，图片按 collection.media 解析
        self.apply_card_style()
        self.update_review_bar()           # 翻面后页脚按钮要跟着启用（翻面前是灰的）

    def apply_card_style(self):
        """卡片自己那套排版：居中、不首行缩进、不两端对齐、正常行距，字号沿用阅读字号。

        书页那套（首行缩进两字 + 两端对齐 + 行距 1.6）放在卡片上会让它一眼不像文档模板，
        所以按卡片重套一遍块格式；颜色/透明度仍由 apply_style 那套统管。
        """
        _card_font = QFont(resolve_font_family(self.config.get("font_family", "Microsoft YaHei")))
        _card_font.setPixelSize(self.book_font_px())
        self.text_edit.setFont(_card_font)
        block_format = QTextBlockFormat()
        block_format.setLineHeight(100, QTextBlockFormat.ProportionalHeight)
        block_format.setAlignment(Qt.AlignHCenter)
        block_format.setTextIndent(0)
        block_format.setTopMargin(0)
        block_format.setBottomMargin(0)
        cursor = QTextCursor(self.text_edit.document())
        cursor.select(QTextCursor.Document)
        cursor.mergeBlockFormat(block_format)
        self.apply_page_margins(cut=False)   # 卡片可以滚动，不做书页那种"退到整行"的底部裁切
        self.text_edit.verticalScrollBar().setValue(0)

    def toggle_review_mode(self):
        if self.review_mode:
            self.exit_review_mode(reason="hotkey")
        else:
            self.enter_review_mode()

    def exit_review_mode(self, restore=True, reason=""):
        """退出背诵：书页按快照原样回来，而且**不写阅读进度**（卡片坐标不是书的位置）。"""
        if not self.review_mode:
            return
        session = self.review_session or {}
        snap = self.review_snapshot
        self.review_mode = False
        self.review_entering = False
        self.review_session = None
        self.review_snapshot = None
        self.update_review_bar()   # 页脚信息立刻收掉，别留在书页上
        if self.review_client is not None:
            client = self.review_client
            if self.anki_worker is not None:
                # 也走后台：退出的那 60ms 不该卡住界面。退出程序时 quit_app 会再同步兜一次，
                # 保证 Anki 窗口绝对不会留在"藏起来"的状态。
                self.anki_call(lambda: (client.leave_review(), client.reveal_anki()),
                               on_ok=lambda _r: self.forget_anki_concealed(), key="leave")
        if restore and snap:
            # 安全文档正盖在卡片上（而且就是从背诵切过来的）：一起收掉，直接回到书。
            # 否则会走进"从安全文档退出→回到卡片"的分支，而背诵这时已经退出了，留下一屏卡片残影。
            if self.safe_mode and (self.safe_snapshot or {}).get("from_review"):
                self.safe_mode = False
                self.safe_snapshot = None
            self.restore_book_state(snap, write_progress=False)
        self.review_timer.stop()
        self.update_tray_tooltip()
        log_event(f"隐形背诵：已退出（{reason or '未说明'}，本次背了 {session.get('counted', 0)} 张）")

    # --- 复习键 ---

    def review_swallow_all(self):
        """偷瞄时是否连空格/回车也全局捕获（设置项；关掉则只有 1-4/U/R/Esc 全局，
        空格/回车留给底下的应用打字）。窗口内不影响：窗口内空格/回车一直是翻面键。"""
        return bool(self.config.get("anki_swallow_keys", True))

    def peek_captures_review_keys(self):
        """偷瞄这一层（全局层）当前该不该捕获卡片交互键。

        只有"偷瞄中 + 当前页是卡片 + 没被安全文档盖住"才捕获。窗口内（非偷瞄）一个钩子
        都不装：卡片交互键和书页一样走窗口 `keyPressEvent`，只有窗口是当前活动窗口时
        才响应——在别的软件里打字再也不会把卡片翻掉或评掉。
        """
        return bool(self.peek_mode and self.review_mode and not self.safe_mode)

    def peek_captures_feed_keys(self):
        """偷瞄这一层要不要把社区键收下来：偷瞄中 + 当前页是社区 + 没被安全文档盖住。"""
        return bool(self.peek_mode and self.feed_mode and not self.safe_mode)

    def on_feed_peek_key(self, key):
        """偷瞄时收到的社区键（信号从钩子线程来，这里是主线程）。"""
        if not self.feed_mode:
            return
        if (self.feed_search_box is not None and not self.feed_search_box.isHidden()
                and self.feed_search_box.hasFocus()):
            return                       # 正在输入框里打字：别把字母当成页面键
        self.on_feed_key(int(key))

    def peek_captures_book_keys(self):
        """偷瞄这一层要不要把书页的翻页/滚动键收下来。

        社区页和卡片页各有自己的一套（见上面两个捕获），这里只管书页。
        安全文档也算书页：内容不同，翻页方式一样。"""
        if not self.peek_mode:
            return False
        if self.feed_mode:
            return False
        if self.review_mode and not self.safe_mode:
            return False
        return True

    def on_peek_book_key(self, name):
        """偷瞄时收到的书页键（主线程）：上下箭头逐行滚，其余整页翻。

        e/t/q 也在这一路（2026-11-12）：统计、目录、滚轮暂放，全都不动偷瞄本身。"""
        if not self.peek_mode:
            return
        if name == "down":
            self.scroll_lines(1)
        elif name == "up":
            self.scroll_lines(-1)
        elif name in ("space", "pagedown", "right", "d"):
            self.scroll_page(1)
        elif name in ("pageup", "left", "c"):
            self.scroll_page(-1)
        elif name == "e":
            self.toggle_peek_panel("stats")
        elif name == "t":
            self.toggle_peek_panel("marks")
        elif name == "q":
            self.toggle_peek_wheel_capture()

    # --- 偷瞄里的统计/目录面板与滚轮暂放（全都不打破 ce 状态） ---

    def toggle_peek_panel(self, kind):
        """偷瞄里 e / t：唤起或收起统计 / 目录面板。

        面板不激活显示（WA_ShowWithoutActivating）：焦点仍留在你正在用的窗口，
        钩子照旧接管滚轮——这就是"不打破 ce 状态"。同一时刻最多浮一个面板：
        按同一个键收起，按另一个键换面板。"""
        if not self.peek_mode:
            return
        cur = getattr(self, "peek_panel", None)
        if cur is not None:
            try:
                same = getattr(cur, "panel_kind", "") == kind
            except RuntimeError:            # 面板已经被 C++ 删了：当成"不是同一个"
                same = False
            self.close_peek_panel()
            if same:
                return
        if kind == "stats":
            dlg = self.open_reading_stats(activate=False)
            if dlg is not None:
                dlg.panel_kind = "stats"
                self.peek_panel = dlg
                self.peek_panel_open = True
        elif kind == "marks":
            dlg = self.open_reading_marks(0, modal=False)
            if dlg is not None:
                dlg.panel_kind = "marks"
                self.peek_panel = dlg
                self.peek_panel_open = True

    def _panel_alive(self, dlg):
        """窗口还活着、并且露着吗。

        PyQt 里 close() + deleteLater() 之后 C++ 那边可能已经真删了，再碰它就抛
        RuntimeError: wrapped C/C++ object ... has been deleted。以前这里只看
        `dlg.isVisible()`，于是"偷瞄里按过 e、面板收掉以后，回到阅读页再按 e 就没反应"
        ——真人 2026-11-12 报的「e 唤出有时候失效」就是这个。
        """
        if dlg is None:
            return False
        try:
            return bool(dlg.isVisible())
        except RuntimeError:
            return False

    def _drop_dialog(self, dlg):
        """把窗口收掉，并把**所有**指着它的引用清干净。

        统计 / 目录窗和偷瞄面板共用同一条引用（open_reading_stats 会写 stats_dialog，
        toggle_peek_panel 再写 peek_panel），只清一个就会剩下一个死引用，下次按键就炸。
        """
        if dlg is None:
            return
        for step in ("close", "deleteLater"):
            try:
                getattr(dlg, step)()
            except Exception:           # 已经被删了：跳过，接着清引用
                pass
        for name in ("stats_dialog", "marks_dialog", "peek_panel"):
            if getattr(self, name, None) is dlg:
                setattr(self, name, None)
        if getattr(self, "peek_panel", None) is None:
            self.peek_panel_open = False

    def close_peek_panel(self):
        """收掉偷瞄里浮着的面板：只关面板，不动偷瞄本身。"""
        self._drop_dialog(getattr(self, "peek_panel", None))
        self.peek_panel = None
        self.peek_panel_open = False

    def on_peek_panel_close(self):
        """偷瞄里按 Esc 且面板开着（钩子发回主线程）：只收面板，不退偷瞄。"""
        if getattr(self, "peek_panel_open", False):
            self.close_peek_panel()

    def toggle_peek_wheel_capture(self):
        """偷瞄里 q：把滚轮暂放给其他窗口，再按 q 收回来继续翻页。

        只改钩子对滚轮的取舍，窗口照浮、按键钩子照旧——偷瞄状态本身不破。
        不弹提示（真人 2026-11-12：按 q 别出提示框）；状态只写日志。"""
        if not self.peek_mode:
            return
        self.peek_wheel_captured = not getattr(self, "peek_wheel_captured", True)
        log_event("偷瞄滚轮：%s" % ("已放行（按 q 恢复）" if not self.peek_wheel_captured
                                   else "已恢复接管"))

    # --- 正常阅读页的 e / t / Esc（不开偷瞄时同样好使） ---

    def toggle_stats_panel_window(self):
        """e：统计窗口开关。开着就收，没开就唤起（看当前打开这本）。"""
        dlg = getattr(self, "stats_dialog", None)
        if self._panel_alive(dlg):
            self._drop_dialog(dlg)
            return
        self.stats_dialog = None            # 死引用先清掉，免得 open 里再撞一次
        self.open_reading_stats()

    def toggle_marks_panel_window(self):
        """t：目录/书签/划线窗口开关（非模态，能边看书边翻目录）。"""
        dlg = getattr(self, "marks_dialog", None)
        if self._panel_alive(dlg):
            self._drop_dialog(dlg)
            return
        self.marks_dialog = None
        self.open_reading_marks(0, modal=False)

    def close_stats_or_marks_panel(self):
        """Esc：统计/目录窗口开着就收掉；一个都没开就返回 False（让给原逻辑）。"""
        closed = False
        for name in ("stats_dialog", "marks_dialog"):
            dlg = getattr(self, name, None)
            if self._panel_alive(dlg):
                self._drop_dialog(dlg)
                closed = True
            elif dlg is not None:
                setattr(self, name, None)       # 死引用：清掉，别留着下次炸
        return closed

    def on_review_key(self, name):
        """复习键回调。信号从钩子线程发过来，QueuedConnection 保证在这里是主线程。"""
        if not self.review_mode:
            return
        s = self.review_session or {}
        try:
            if name in ("space", "enter"):
                if s.get("shown"):
                    # 翻面之后空格**不评分**：Anki 那边空格=良好，误按一下就把这张卡的
                    # 排程改了；要评分就明确按 1-4（Anki 给的按钮顺序）
                    self.review_hint("用 1/2/3/4 评分（按 Anki 给的按钮顺序）")
                else:
                    self.review_show_answer()
            elif name in ("1", "2", "3", "4"):
                self.review_grade_button(int(name))
            elif name == "u":
                self.review_undo()
            elif name == "r":
                self.review_play_audio()
            elif name == "esc":
                self.exit_review_mode(reason="esc")
        except Exception as e:
            log_event(f"复习键处理异常：{type(e).__name__}")   # 只记类型，不记卡片内容

    def review_show_answer(self):
        """翻面：让 Anki 翻（后台线程），拿到回执再渲染答案那面并放这一面的音频。"""
        s = self.review_session
        if not s or not s.get("card") or s.get("shown"):
            return
        if "reveal" in self.anki_inflight:
            return
        client = self.anki_client()
        prev_id = s.get("card_id")
        at_seq = int(s.get("seq", 0))

        def job():
            client.show_answer()
            client.play_audio()          # 翻面自动放这一面（Anki 自己的语义）
            return client.current_card()

        def done(card):
            s2 = self.review_session
            if not s2 or s2.get("card_id") != prev_id or int(s2.get("seq", 0)) != at_seq:
                return                   # 这中间已经翻页/退出了：结果作废，别盖回来
            s2["shown"] = True
            if card:
                s2["card"] = card
            self.render_card()

        def failed(exc):
            if isinstance(exc, AnkiBusy):
                self.review_note_busy()
            else:
                self.review_hint(f"翻面失败：{self.review_err_text(exc)}", 2500)
                self.review_poll(force=True)

        self.anki_call(job, on_ok=done, on_err=failed, key="reveal")

    def review_play_audio(self):
        """放当前这一面的音频。交给 Anki 自己的 guiPlayAudio：它懂 [sound:]、{{tts:}} 与
        自动播放策略，比我们自己抽标签再找播放器准得多。"""
        if not self.review_mode or not ANKI_CLIENT_OK:
            return
        client = self.anki_client()
        self.anki_call(lambda: client.play_audio(), key="audio")

    def review_grade_button(self, button):
        """按 Anki 实际给出的按钮评分（全程在后台线程，界面不等）。

        `buttons` 是唯一真源（通常 [1,2,3,4]，学习步/FSRS 下可能只有 2 个）；按到没提供的
        那个 Anki 会**返回 False**，这时当"没评上"处理，绝不假装前进。
        对账也在后台做：屏幕上的 cardId 和 Anki 的当前卡不一致就只重渲、这一下不评分。
        """
        s = self.review_session
        if not s or not s.get("card"):
            return
        if not s.get("shown"):
            # 和 Anki 一样：没翻面就没有评分按钮。键盘是全局可达的（偷瞄层），
            # 少了这道门，翻面前手滑按到 1-4 就会把卡片直接评掉。
            self.review_hint("先翻面再评分（空格 / 点一下卡片）", 2000)
            return
        buttons = s["card"].get("buttons") or [1, 2, 3, 4]
        if button not in buttons:
            self.review_hint(f"这张卡只有这些按钮：{'/'.join(str(b) for b in buttons)}", 2600)
            return
        if "grade" in self.anki_inflight:
            self.review_hint("上一张还在处理…", 1200)   # 连按两下也绝不会答两张卡
            return
        prev_id = s.get("card_id")
        deck = s.get("deck")
        client = self.anki_client()

        def job():
            cur = client.current_card()
            if (cur or {}).get("cardId") != prev_id:
                return {"stale": True, "card": cur}
            accepted, nxt = client.answer_and_next(button, prev_id)
            if not accepted:
                return {"accepted": False, "card": cur}
            return {"accepted": True, "card": nxt,
                    "stats": client.deck_stats([deck]), "reviewed": client.reviewed_today()}

        self.anki_call(job, on_ok=lambda r: self.finish_grade(r),
                       on_err=lambda e, b=button: self.fail_grade(b, e), key="grade")

    def finish_grade(self, r):
        s = self.review_session
        if not s:
            return
        if r.get("stale"):
            self.review_load_card(r.get("card"))
            self.review_hint("这张卡已经变了，已换成 Anki 当前的卡", 2600)
            return
        if not r.get("accepted"):
            self.review_load_card(r.get("card"))
            self.review_hint("Anki 没接受这个评分（按钮变了？已重新对账）", 3000)
            return
        s["counted"] = int(s.get("counted", 0)) + 1
        s["busy_retries"] = 0
        self.apply_counts(r.get("stats"), r.get("reviewed"))
        self.review_load_card(r.get("card"))
        log_event(f"隐形背诵：评分成功（本次第 {s['counted']} 张）")

    def fail_grade(self, button, exc):
        if isinstance(exc, AnkiBusy):
            self.review_note_busy(pending=button)
        else:
            self.review_hint(f"评分失败：{self.review_err_text(exc)}", 3000)
            self.review_poll(force=True)

    def review_note_busy(self, pending=None):
        """Anki 正忙（同步 / 媒体检查 / 导入 / 查库）——**绝不把评分悄悄吞掉**。

        退避重试（2 秒起，最多 5 次），并把状态讲清楚；实在评不上就明确提示，
        让人自己决定是等一下还是回 Anki 里点。
        """
        s = self.review_session
        if s is None:
            return
        retries = int(s.get("busy_retries", 0))
        wait = 2.0
        self.review_busy_until = time.time() + wait
        if pending and retries < 5:
            s["busy_retries"] = retries + 1
            self.review_hint(f"Anki 正在同步/忙，{int(wait)} 秒后自动重试这次评分", 3000)
            QTimer.singleShot(int(wait * 1000) + 200, lambda b=pending: self.review_grade_button(b))
        else:
            self.review_hint("Anki 一直在忙，这次评分没记上——等它同步完再按一次", 4000)
        log_event("隐形背诵：Anki 忙（已退避重试）")

    def review_poll(self, force=False, with_counts=False):
        """取一次 Anki 的当前卡，和屏幕上的对账（后台线程，界面不等）。

        计数那两趟（getDeckStats 也是 60ms）不必每拍都拉，默认每 4 拍一次。
        """
        s = self.review_session
        if not s or not ANKI_CLIENT_OK:
            return
        if "poll" in self.anki_inflight:
            return
        deck = s.get("deck")
        client = self.anki_client()
        self.review_poll_tick += 1
        want_counts = bool(with_counts or force or self.review_poll_tick % 4 == 0)
        at_seq = int(s.get("seq", 0))     # 发车时屏幕是第几版

        def job():
            out = {"card": client.current_card()}
            if want_counts:
                out["stats"] = client.deck_stats([deck])
                out["reviewed"] = client.reviewed_today()
            return out

        self.anki_call(job, on_ok=lambda r, f=force, q=at_seq: self.finish_poll(r, f, q),
                       on_err=self.fail_poll, key="poll")

    def finish_poll(self, r, force=False, at_seq=None):
        s = self.review_session
        if not s:
            return
        if at_seq is not None and int(s.get("seq", 0)) != at_seq:
            # 这趟发出去之后屏幕已经换过卡（评分/翻面/撤销回来了）。它读到的是换卡**之前**
            # 的快照：照着它加载会把刚评完的新卡又盖回上一张——看着就是"翻页了但内容没变"。
            return
        if "stats" in r:
            self.apply_counts(r.get("stats"), r.get("reviewed"))
        card = r.get("card")
        if not card:
            if s.get("card") is not None:
                s["card"] = None
                s["card_id"] = None
                s["shown"] = False
                self.review_render_placeholder("这个牌组今天已经清完了")
                self.update_review_bar()
            return
        if s.get("card_id") != card.get("cardId"):
            self.review_load_card(card)
            if force:
                self.review_hint("这张卡已经变了，已换成 Anki 当前的卡", 2600)

    def fail_poll(self, exc):
        if isinstance(exc, AnkiBusy):
            self.review_busy_until = time.time() + 3.0    # 它在忙就别催，安静等
            return
        log_event(f"对账失败：{self.review_err_text(exc)}")

    def review_undo(self):
        """撤销。注意 Anki 这个是**全局**撤销栈（collection.undo），不只是撤销上一次评分。"""
        if not self.review_mode:
            return
        client = self.anki_client()
        deck = (self.review_session or {}).get("deck")
        at_seq = int((self.review_session or {}).get("seq", 0))

        def job():
            client.undo()
            return (client.current_card(), client.deck_stats([deck]) if deck else None)

        def done(res):
            card, stats = res
            s = self.review_session
            if s is not None and int(s.get("seq", 0)) != at_seq:
                return              # 期间已经换卡：撤销的结果不许盖回去
            if s and s.get("counted"):
                s["counted"] = int(s["counted"]) - 1
            self.apply_counts(stats, None)
            self.review_load_card(card)
            self.review_hint("已撤销（Anki 的全局撤销栈）", 2000)

        def failed(exc):
            if isinstance(exc, AnkiBusy):
                self.review_note_busy()
            else:
                self.review_hint(f"撤销失败：{self.review_err_text(exc)}", 2500)

        self.anki_call(job, on_ok=done, on_err=failed, key="undo")

    def review_tick(self):
        """低频对账的节拍：窗口可见时才查（实际查询在后台线程）。"""
        if not self.review_mode or not self.isVisible() or self.isMinimized():
            return
        if time.time() < self.review_busy_until:
            return
        self.review_poll()

    def _sample_desktop_color(self):
        """取窗口旁边那 1 个像素的颜色（窗口贴左边时改取右边）；取不到给 None。"""
        screen = QApplication.primaryScreen()
        if not screen:
            return None

        pick_x = self.x() - 5
        pick_y = self.y() + 10

        if pick_x < 0:
            pick_x = self.x() + self.width() + 5

        pixmap = screen.grabWindow(0, pick_x, pick_y, 1, 1)
        img = pixmap.toImage()
        if img.width() <= 0:
            return None
        return img.pixelColor(0, 0)

    def _auto_text_color(self, color):
        """挑黑字还是白字，**带迟滞**。

        原来按 0.299R+0.587G+0.114B > 128 一刀切：壁纸颜色在临界线附近飘一点点，
        整页字就黑→白→黑地翻。透底档看不太出来，实色档下那就是一片字在那儿闪
        （真人 2026-11-06 问「实色的时候文字显示效果能优化吗」）。现在两头留 12 的死区：
        当前是黑字，要暗到 116 以下才改白；当前是白字，要亮到 140 以上才改黑。
        """
        lum = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
        cur_dark = getattr(self, "_auto_text_dark", None)
        if cur_dark is None:
            rgb = (0, 0, 0) if lum > 128 else (255, 255, 255)
        elif cur_dark:
            rgb = (0, 0, 0) if lum > 116 else (255, 255, 255)
        else:
            rgb = (255, 255, 255) if lum < 140 else (0, 0, 0)
        self._auto_text_dark = rgb == (0, 0, 0)   # 状态在函数里自己记，谁调用都一致
        return rgb

    def adjust_color_to_background(self):
        if not self.isVisible() or not self.config.get("auto_mode"):
            self.chameleon_timer.stop()
            return

        color = self._sample_desktop_color()
        if color is None:
            return

        bg_key = (color.red(), color.green(), color.blue())
        if bg_key != getattr(self, "_auto_bg_key", None):
            self._auto_bg_key = bg_key
            self.content_frame.set_auto_bg_color(color)

        base_text_color = self._auto_text_color(color)
        user_alpha = int(self.config.get("opacity", 0.9) * 255)
        sig = (base_text_color, user_alpha)
        if sig == getattr(self, "_auto_text_sig", None):
            # 底色和字色都没变：不要每 500ms 重刷一遍样式表——那会让整页正文
            # 重新 polish + 重排 + 重画，实色档下看着就是一片字在微微动。
            return
        self._auto_text_sig = sig
        rgba_color = f"rgba({base_text_color[0]}, {base_text_color[1]}, {base_text_color[2]}, {user_alpha})"

        self.text_edit.setStyleSheet(f"""
            QTextEdit {{
                color: {rgba_color};
                background-color: transparent;
                padding: 0px; margin: 0px; border: none;
            }}
        """)

    def apply_style(self):
        self.set_ghost_veil(False)      # 正常样式回来了：幽灵那层罩子先摘掉
        self._auto_bg_key = None        # 样式整页换过了，取色缓存作废，下一拍重刷一次
        self._auto_text_sig = None
        # 刷样式会重排（字号/行距/页边距都在里面），重排前先认住"现在正看的那一行"，
        # 重绘时拿它当页首——否则每次刷样式都从本页最上面重铺，看着就是"阅读进度老是跳回"。
        anchor = self.current_top_offset()
        font_family = resolve_font_family(self.config.get('font_family', 'Microsoft YaHei'))
        font = QFont(font_family)
        font.setPixelSize(self.book_font_px())      # 字号是像素，和社区页同一套单位
        font.setWeight(clamp_config_int(self.config, "font_weight", QFont.Normal, 0, 99))

        self.text_edit.setFont(font)
        # 文档默认字体跟着一起钉：社区页/卡片页会把它换掉，而书页重排时"没写内联字体的那些块"
        # 吃的就是它——只改控件字体不改它，退出社区页后仍可能露出一块社区页的字号。
        self.text_edit.document().setDefaultFont(QFont(font))

        fm = QFontMetrics(font)
        # 最小窗口高度按实际排版算（行距 + 上下页边距），否则压到一行高时会被裁掉
        self.single_line_height = max(
            1,
            int(fm.lineSpacing() * self.line_spacing_percent() / 100) + 2 * self.page_margin_px(),
        )
        self.apply_text_format()
        base_css = "padding: 0px; margin: 0px; border: none;"

        if self.config.get("auto_mode", False):
            self.setWindowOpacity(1.0)
            self.content_frame.set_mode(True)
            self.content_frame.set_solid_bg(bool(self.config.get("auto_bg_solid", False)))
            self.content_frame.setStyleSheet("background: transparent; border: none;")
            self.content_frame.set_draw_corners(bool(self.config.get("show_corners", True)))
            self.chameleon_timer.start()
            self.adjust_color_to_background()
        else:
            self.chameleon_timer.stop()
            self.content_frame.set_draw_corners(False)
            self.setWindowOpacity(self.config["opacity"])
            self.setStyleSheet("")
            self.content_frame.set_mode(False)
            frame_style = f"""
                CornerFrame {{
                    background-color: {self.config['bg_color']};
                    border-radius: 5px;
                }}
            """
            self.content_frame.setStyleSheet(frame_style)
            text_style = f"""
                QTextEdit {{
                    color: {self.config['text_color']};
                    background-color: transparent;
                    {base_css}
                }}
            """
            self.text_edit.setStyleSheet(text_style)

        # 本地模式下样式改了就得重排重铺（页边距/字号/行距都在这条路上）。
        # 这句原来只写在"非自动挡"分支里，自动挡（变色龙）下去改页边距/字号就不重排，
        # 得等下一次翻页才生效——看着就是"调了没反应"。按锚点重绘，落点不变。
        if self.feed_mode:
            self.render_feed()     # 社区页跟着字号/字体/颜色一起变（和书页、卡片页同一套设置）
        elif self.review_mode and not self.safe_mode:
            self.render_card()     # 背诵中改字号/字体：只重渲当前卡（一个字节的进度都不碰）
        elif self.is_local_mode:
            self.repage_to(anchor)
        self.update_review_bar()   # 页脚（还剩多少 + 各评分键的后果）跟着字号/颜色与模式走

    def set_ghost_veil(self, on):
        """把"幽灵态"落到控件上：正文（含内联颜色、图、表格）一起藏掉，滚动位置不动。

        以前只改文字控件的 `color`：书页那种**没写内联颜色**的正文会跟着透明，可社区页
        和卡片页的正文全是内联色（标题强调色、灰色小字、表格），只改控件颜色压不住，
        于是"幽灵模式在社区模式没生效"（真人 2026-10-22）。alpha=0 的图形效果只管
        要不要画，进出各切一次，不重排、不跳行。
        """
        on = bool(on)
        if on == bool(getattr(self, "_ghost_veil_on", False)):
            return
        self._ghost_veil_on = on
        if on:
            eff = QGraphicsOpacityEffect(self.text_edit)
            eff.setOpacity(0.0)
            self.text_edit.setGraphicsEffect(eff)
            self._ghost_effect = eff        # 留住引用：被回收的效果会当场失效
        else:
            self.text_edit.setGraphicsEffect(None)
            self._ghost_effect = None

    def enterEvent(self, event):
        self.is_mouse_in = True
        self.ghost_veiled = False  # 回来就把划线一起显示出来
        if self.config.get("ghost_mode", False):
            self.apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.is_mouse_in = False
        if self.peek_mode:
            return  # 偷瞄期间光标在外面是常态，别把窗口淡到透明
        if self.is_settings_open or self.is_popup_open or self.is_resizing or self.is_moving:
            return

        global_pos = QCursor.pos()
        local_pos = self.mapFromGlobal(global_pos)
        if self.rect().contains(local_pos): return

        if self.config.get("ghost_mode", False):
            self._ghost_out()
        super().leaveEvent(event)

    def _ghost_out(self):
        """幽灵态（鼠标离开窗口）：把字藏掉；融景**实色档**下整扇窗一起淡出去。

        老档（alpha 2）的底色本来就是"几乎全透、只借桌面颜色"，留着它正好——
        所以只藏字、窗口不淡。实色档的底色是不透明的（alpha 255），只藏字会剩下
        一块**实色空白**（真人 2026-11-05：「背景实色的时候鼠标不在页面应该是透明的，
        现在是实色空白」），所以这一档跟普通档一样，让窗口整体淡到几乎看不见。
        """
        # 幽灵态下正文会变透明，高亮色块必须一起藏起来，
        # 否则"透明窗口上浮着几条彩色带子"，一眼就露馅
        self.ghost_veiled = True
        self.text_edit.setExtraSelections([])
        if self.config.get("auto_mode", False):
            # 变色龙：窗口底色留着（那是跟壁纸配出来的），只把"字"藏掉。
            # 注意社区页/卡片页的正文是**内联颜色**，改控件 `color` 压不住它们，
            # 所以这里罩一层 alpha=0 的图形效果（见 set_ghost_veil）。
            self.chameleon_timer.stop()
            self.content_frame.set_draw_corners(False)
            self.set_ghost_veil(True)
            if self.config.get("auto_bg_solid", False):
                self.setWindowOpacity(0.005)
            else:
                self.setWindowOpacity(1.0)
        else:
            self.setWindowOpacity(0.005)

    def is_in_resize_area(self, pos):
        rect = self.rect()
        resize_rect = QRect(rect.width() - self.resize_margin,
                            rect.height() - self.resize_margin,
                            self.resize_margin, self.resize_margin)
        return resize_rect.contains(pos)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.is_in_resize_area(event.pos()):
                self.is_resizing = True
                self.is_moving = False
            else:
                self.is_moving = True
                self.is_resizing = False
                self.oldPos = event.globalPos()

    def mouseMoveEvent(self, event):
        if self.is_in_resize_area(event.pos()):
            self.setCursor(Qt.SizeFDiagCursor)
        elif not self.is_resizing:
            self.setCursor(Qt.ArrowCursor)

        if event.buttons() == Qt.LeftButton:
            if self.is_resizing:
                # 先认住"现在正看的那一行"（用旧排版量），重排后让它仍然停在页首
                anchor = self.current_top_offset()
                new_w = max(event.pos().x(), 100)
                min_h = getattr(self, 'single_line_height', 20)
                new_h = max(event.pos().y(), min_h)
                self.resize(new_w, new_h)
                self.repage_after_resize(anchor)

            elif self.is_moving:
                delta = QPoint(event.globalPos() - self.oldPos)
                self.move(self.x() + delta.x(), self.y() + delta.y())
                self.oldPos = event.globalPos()

            if self.config.get("auto_mode"):
                self.adjust_color_to_background()

    def repage_after_resize(self, anchor=None, force=False):
        """缩放（以及改字号/改排版后）把**当前这一页**重排到新几何上。

        以前这里只会 `repage_to(anchor)`——那是给书页写的：卡片页的 `local_full_text`
        是空壳，`repage_to` 第一行就 return，于是卡片页缩放后 viewport 边距还停在旧高度。
        实测 429x787 → 429x460：viewport 从 512 掉到 185，下边距却还是 229（比可见高度
        还大），正文直接被挤没——这就是"缩放就出错"。

        拖动时每个鼠标事件都会进来，所以节流到 20 次/秒，松手时 force 收一次尾。
        """
        if not self.is_local_mode:
            return
        now = time.time()
        if not force and now - self._last_resize_repage < 0.05:
            return
        self._last_resize_repage = now
        if self.feed_mode:
            keep = self.text_edit.verticalScrollBar().value()
            self.render_feed()      # 宽度变了：卡片间距、图片宽度、页脚文字都跟着重排
            self.text_edit.verticalScrollBar().setValue(keep)
            self.feed_search_place()
            return
        if self.review_mode and not self.safe_mode:
            keep = self.text_edit.verticalScrollBar().value()
            self.render_card()      # 里面会 apply_card_style() → apply_page_margins()，几何跟着新高度
            self.text_edit.verticalScrollBar().setValue(keep)
            self.fill_review_bar()  # 页脚文字跟着新宽度取舍（只重跑文字，不重套样式表）
            return
        self.repage_to(self.current_top_offset() if anchor is None else anchor)

    def mouseReleaseEvent(self, event):
        was_resizing = self.is_resizing
        self.is_resizing = False
        self.is_moving = False
        if was_resizing:
            self.repage_after_resize(force=True)   # 松手收尾：节流期间丢掉的那几像素补回来
        self.setCursor(Qt.ArrowCursor)
        self.save_config()

    # ================= 划线高亮 / 书签 =================
    def book_key(self):
        """当前书的存储键。网络书这轮不启用（正文会重新拉取，锚点不稳，不做半吊子）。"""
        if self.is_local_mode and self.local_file_path:
            return os.path.normcase(os.path.abspath(self.local_file_path))
        return None

    def book_store(self):
        key = self.book_key()
        if not key:
            return None
        store = self.annotations.get(key)
        if not isinstance(store, dict):
            store = {}
            self.annotations[key] = store
        store.setdefault("highlights", [])
        store.setdefault("bookmarks", [])
        return store

    def highlights_for_book(self):
        store = self.book_store()
        return sorted(store["highlights"], key=lambda h: int(h.get("start", 0))) if store else []

    def bookmarks_for_book(self):
        store = self.book_store()
        return sorted(store["bookmarks"], key=lambda b: int(b.get("pos", 0))) if store else []

    def persist_annotations(self):
        save_annotations(self.annotations)
        try:
            self.sync_kick("annotations")
        except Exception:
            pass

    def chapter_at(self, offset):
        """这个偏移落在哪一章：返回 (标题, 层级)。epub 用目录，txt 用标题行兜底。"""
        title, level = "", 1
        for entry in (self.local_chapters or []):
            name, off = entry[0], entry[1]
            if int(off) <= offset:
                title = str(name).strip()
                level = int(entry[2]) if len(entry) > 2 else 1
            else:
                break
        if not title and self.local_heading_offsets:
            best = -1
            for off in self.local_heading_offsets:
                if off <= offset and off > best:
                    best = off
            if best >= 0:
                title = self.local_full_text[best:best + 40].split("\n")[0].strip()
        return title, max(1, int(level or 1))

    def chapter_title_at(self, offset):
        return self.chapter_at(offset)[0]

    def snippet_at(self, offset, length=60):
        return " ".join(self.local_full_text[offset:offset + length].split())

    def color_icon(self, name):
        pm = QPixmap(14, 14)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(highlight_color(name, 255))
        p.drawRoundedRect(1, 1, 12, 12, 3, 3)
        p.end()
        return QIcon(pm)

    def apply_highlight_selections(self):
        """把落在当前缓冲区里的划线画成 ExtraSelection。
        绝不动正文——正文一变，翻页的几何测量就跟着错（"已恢复进度"覆盖正文那个坑）。"""
        if self.feed_mode:
            # 社区页的选中高亮是它自己的 extra selection：这里一清，卡片上的选中标记就没了
            return
        if not (self.is_local_mode and self.local_full_text) or self.ghost_veiled or self._book_veiled():
            # 安全文档/背诵模式下一条高亮都不画：页面上那几条彩色横条比书页本身还露馅，
            # 而且在卡片上按卡的偏移画高亮，等于把书的划线挪到别的内容上
            self.text_edit.setExtraSelections([])
            return
        base = self.local_start_index
        buf_len = len(self.text_edit.toPlainText())
        buf_end = base + buf_len
        selections = []
        for hl in self.highlights_for_book():
            if hl.get("orphan"):
                continue
            try:
                s, e = int(hl["start"]), int(hl["end"])
            except Exception:
                continue
            if e <= base or s >= buf_end or e <= s:
                continue
            ls = max(s, base) - base
            le = min(min(e, buf_end) - base, buf_len)
            if le <= ls:
                continue
            cursor = QTextCursor(self.text_edit.document())
            cursor.setPosition(ls)
            cursor.setPosition(le, QTextCursor.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setBackground(highlight_color(hl.get("color", "yellow")))
            if hl.get("note"):
                # 有笔记的划线加一条虚线，作为"这里写着东西"的标记
                r, g, b = ANNOTATION_COLORS.get(hl.get("color", "yellow"), (255, 214, 102))
                fmt.setUnderlineStyle(QTextCharFormat.DashUnderline)
                fmt.setUnderlineColor(QColor(r, g, b, 255))
            sel = QTextEdit.ExtraSelection()
            sel.cursor = cursor
            sel.format = fmt
            selections.append(sel)
        self.text_edit.setExtraSelections(selections)

    def find_highlight_at(self, offset):
        """包含该偏移的划线；重叠时取最短的（最贴近点击意图）。"""
        if offset is None:
            return None
        hits = []
        for hl in self.highlights_for_book():
            if hl.get("orphan"):
                continue
            try:
                if int(hl["start"]) <= offset < int(hl["end"]):
                    hits.append(hl)
            except Exception:
                continue
        if not hits:
            return None
        return min(hits, key=lambda h: int(h["end"]) - int(h["start"]))

    def find_highlight_by_id(self, hid):
        for hl in self.highlights_for_book():
            if hl.get("id") == hid:
                return hl
        return None

    def create_highlight(self, start, end, text, color=None):
        store = self.book_store()
        if not store:
            return None
        color = color or self.highlight_default_color
        # 同一段文字重复确认只留一条：之前"点一下又划一次"就是这么冒出来的
        for hl in store["highlights"]:
            try:
                if int(hl.get("start", -1)) == int(start) and int(hl.get("end", -1)) == int(end):
                    hl["color"] = color
                    self.persist_annotations()
                    self.apply_highlight_selections()
                    return hl
            except Exception:
                continue
        hl = {"id": f"h{int(time.time() * 1000)}", "start": int(start), "end": int(end),
              "text": text, "color": color, "note": "",
              "created": time.strftime("%Y-%m-%d %H:%M")}
        store["highlights"].append(hl)
        self.persist_annotations()
        self.apply_highlight_selections()
        log_event(f"划线 +{end - start}字 @ {start}（{os.path.basename(self.local_file_path)}）")
        return hl

    def set_highlight_color(self, hid, color):
        hl = self.find_highlight_by_id(hid)
        if not hl:
            return
        hl["color"] = color
        self.highlight_default_color = color  # 用过的颜色就是下次默认
        self.persist_annotations()
        self.apply_highlight_selections()

    def edit_highlight_note(self, hid):
        hl = self.find_highlight_by_id(hid)
        if not hl:
            return
        self.is_popup_open = True
        try:
            text, ok = QInputDialog.getMultiLineText(self, "笔记", "为这条划线写点什么：",
                                                     hl.get("note", ""))
        finally:
            self.is_popup_open = False
        if ok:
            hl["note"] = text.strip()
            self.persist_annotations()
            self.apply_highlight_selections()

    def copy_highlight_text(self, hl):
        QApplication.clipboard().setText(hl.get("text", ""))
        QToolTip.showText(QCursor.pos(), "已复制划线原文", self)

    def delete_highlight(self, hid):
        store = self.book_store()
        hl = self.find_highlight_by_id(hid)
        if not (store and hl):
            return
        if hl.get("note"):
            # 带笔记的要二次确认，笔记删了找不回来
            self.is_popup_open = True
            try:
                ret = QMessageBox.question(
                    self, "取消划线",
                    "这条划线带笔记，一起删除吗？\n\n笔记：" + hl["note"][:200],
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            finally:
                self.is_popup_open = False
            if ret != QMessageBox.Yes:
                return
        store["highlights"] = [h for h in store["highlights"] if h.get("id") != hid]
        self.persist_annotations()
        self.apply_highlight_selections()

    def delete_bookmark(self, bid):
        store = self.book_store()
        if not store:
            return
        store["bookmarks"] = [b for b in store["bookmarks"] if b.get("id") != bid]
        self.persist_annotations()

    def toggle_bookmark(self):
        if self._book_veiled() or not (self.is_local_mode and self.local_full_text):
            return
        store = self.book_store()
        if not store:
            return
        pos = int(self.local_start_index)
        exist = next((b for b in store["bookmarks"] if int(b.get("pos", -1)) == pos), None)
        if exist:
            store["bookmarks"] = [b for b in store["bookmarks"] if b.get("id") != exist.get("id")]
            message = "已取消本页书签"
        else:
            store["bookmarks"].append({
                "id": f"b{int(time.time() * 1000)}", "pos": pos,
                "snippet": self.snippet_at(pos), "chapter": self.chapter_title_at(pos),
                "created": time.strftime("%Y-%m-%d %H:%M")})
            message = "已收藏本页（Ctrl+L 看书签）"
        self.persist_annotations()
        # 提示用浮动气泡，绝不往正文里写消息（写正文会毁掉翻页测量）
        QToolTip.showText(self.mapToGlobal(QPoint(self.width() // 2, 6)), message, self,
                          QRect(0, 0, 1, 1), 1600)
        log_event("书签: " + message)

    def validate_annotations(self):
        """换过书本文件时偏移会错位：按原文片段在 ±3000 字内找回，找不回的标记失效但不删。"""
        store = self.book_store()
        if not (store and self.local_full_text):
            return
        text = self.local_full_text
        changed = False
        for hl in store["highlights"]:
            snip = hl.get("text", "")
            try:
                s, e = int(hl["start"]), int(hl["end"])
            except Exception:
                hl["orphan"] = True
                changed = True
                continue
            if not snip or text[s:e] == snip:
                hl.pop("orphan", None)
                continue
            found = text.find(snip, max(0, s - 3000), s + 3000 + len(snip))
            if found < 0:
                found = text.find(snip)
            if found >= 0:
                hl["start"], hl["end"] = found, found + len(snip)
                hl.pop("orphan", None)
            else:
                hl["orphan"] = True
            changed = True
        for bm in store["bookmarks"]:
            snip = bm.get("snippet", "")
            try:
                pos = int(bm["pos"])
            except Exception:
                continue
            if not snip or " ".join(text[pos:pos + len(snip)].split()) == snip:
                continue
            found = text.find(snip, max(0, pos - 3000), pos + 3000 + len(snip))
            if found < 0:
                found = text.find(snip)
            if found >= 0:
                bm["pos"] = found
                changed = True
        if changed:
            self.persist_annotations()
            log_event("划线/书签位置已按原文校正")

    def _inside_char_rect(self, pos, index):
        """点是不是落在这一个字的格子里（用来容忍"点在标记的右半边"）。"""
        try:
            doc = self.text_edit.document()
            a, b = QTextCursor(doc), QTextCursor(doc)
            a.setPosition(index)
            b.setPosition(index + 1)
            ra, rb = self.text_edit.cursorRect(a), self.text_edit.cursorRect(b)
            if ra.top() != rb.top():
                return False          # 跨行：这个位置是换行处，不算
            return (ra.left() - 2 <= pos.x() <= rb.left() + 2
                    and ra.top() - 2 <= pos.y() <= ra.bottom() + 2)
        except Exception:
            return False

    def reading_link_at(self, pos):
        """正文里这个点能不能跳（注释标记 / 回链），返回对面那一处的字符偏移。"""
        links = getattr(self, "book_links", None)
        if not links or self.feed_mode:
            return None
        if not (self.is_local_mode and self.local_full_text) or self._book_veiled():
            return None
        if not self.displayed_is_local_page():
            return None
        try:
            doc_pos = self.text_edit.cursorForPosition(pos).position()
        except Exception:
            return None
        base = self.local_start_index + int(doc_pos)
        if base in links:
            return links[base]
        if (base - 1) in links and self._inside_char_rect(pos, base - 1):
            return links[base - 1]      # 点在标记右半边时，光标会落到它后面那一格
        return None

    def follow_reading_link(self, pos):
        """点在注释标记上：跳到注释；点在注释的标记上：跳回原文。返回是否跳了。"""
        target = self.reading_link_at(pos)
        if target is None:
            return False
        self.jump_to_offset(target)
        log_event(f"注释跳转 -> {target}")
        return True

    def jump_to_offset(self, offset):
        if not self.local_full_text:
            return
        self.local_page_history = []
        self.local_start_index = max(0, min(int(offset), max(0, len(self.local_full_text) - 1)))
        if not self._book_veiled():
            self.config["last_local_pos"] = self.local_start_index
            self.save_config()
        self.render_local_page()

    def open_reading_marks(self, initial_tab=0, modal=True):
        """目录 / 书签 / 划线窗口。

        modal=True（Ctrl+L / 右键菜单 / 书架，老行为）：模态，选完才回正文。
        modal=False（阅读页 t / 偷瞄里的 t）：非模态浮窗，能边看书边翻；
        双击条目跳转后自己关。非模态时返回窗口，调用方要留引用。"""
        if self._book_veiled() or not self.is_local_mode:
            return None
        if modal:
            self.is_popup_open = True
            try:
                dialog = ReadingMarksDialog(self, initial_tab)
                dialog.installEventFilter(self)
                if dialog.exec_() == QDialog.Accepted and dialog.jump_offset is not None:
                    self.jump_to_offset(dialog.jump_offset)
                dialog.deleteLater()
            finally:
                self.is_popup_open = False
            return None
        dialog = ReadingMarksDialog(self, initial_tab)
        dialog.installEventFilter(self)
        self._forget_marks_dialog()
        dialog.setAttribute(Qt.WA_ShowWithoutActivating)
        dialog.finished.connect(self._on_marks_finished)
        dialog.show()
        self.marks_dialog = dialog
        return dialog

    def _forget_marks_dialog(self):
        self._drop_dialog(getattr(self, "marks_dialog", None))
        self.marks_dialog = None

    def _on_marks_finished(self, code):
        """非模态目录窗收场（双击跳转 accept / Esc 或点 X reject）：跳转并清引用。"""
        dlg = self.sender()
        if dlg is None:
            return
        if code == QDialog.Accepted and getattr(dlg, "jump_offset", None) is not None:
            self.jump_to_offset(dlg.jump_offset)
        if getattr(self, "marks_dialog", None) is dlg:
            self.marks_dialog = None
        if getattr(self, "peek_panel", None) is dlg:
            self.peek_panel = None
            self.peek_panel_open = False
        dlg.deleteLater()

    def export_annotations(self):
        """当前这本（笔记本里那条路的入口）。"""
        if self._book_veiled():
            return None
        if not (self.is_local_mode and self.local_file_path):
            QMessageBox.information(self, "导出", "先打开一本本地书。")
            return None
        return self.export_annotations_for(self.local_file_path)

    def book_chapters_for(self, path):
        """给一本书算 (章节, 标题行, 全文)：导出笔记要按章分组，书没开着也得能算。"""
        try:
            if str(path).lower().endswith(".epub"):
                text, chapters, headings, _links = load_epub_with_headings(path)
                return list(chapters or []), set(headings or ()), text or ""
            with open(path, "r", encoding="utf-8-sig") as f:
                text = f.read()
        except UnicodeDecodeError:
            try:
                with open(path, "r", encoding="gb18030") as f:
                    text = f.read()
            except Exception:
                return [], set(), ""
        except Exception:
            return [], set(), ""
        headings = detect_txt_headings(text)
        return txt_chapters_from_headings(text, headings), headings, text

    @staticmethod
    def chapter_title_in(chapters, headings, text, offset):
        """(章节名, 层级)：epub 用目录、txt 用标题行兜底——和 chapter_at 一个口径。"""
        title, level = "", 1
        for entry in (chapters or []):
            if int(entry[1]) <= offset:
                title = str(entry[0]).strip()
                level = int(entry[2]) if len(entry) > 2 else 1
            else:
                break
        if not title and headings:
            best = -1
            for off in headings:
                if off <= offset and off > best:
                    best = off
            if best >= 0 and best < len(text):
                title = text[best:best + 40].split("\n")[0].strip()
        return title, max(1, int(level or 1))

    def export_annotations_for(self, path, title=None):
        """把**指定那本**的划线/书签导成 Markdown：书架上选中的那本也能导。"""
        if self._book_veiled():
            return None
        if not path:
            QMessageBox.information(self, "导出", "先选一本书。")
            return None
        key = os.path.normcase(os.path.abspath(path))
        store = (self.annotations or {}).get(key) or {}
        highlights = sorted(store.get("highlights") or [],
                            key=lambda h: int(h.get("start", 0)))
        bookmarks = sorted(store.get("bookmarks") or [],
                           key=lambda b: int(b.get("pos", 0)))
        if not highlights and not bookmarks:
            QMessageBox.information(self, "导出", "这本书还没有划线和书签。")
            return None
        is_open = bool(self.is_local_mode and self.local_file_path
                       and os.path.normcase(os.path.abspath(self.local_file_path)) == key)
        if is_open:
            # 就是当前这本：现成的目录和标题行直接用，不必重读一遍文件
            chapters = list(self.local_chapters or [])
            headings = set(self.local_heading_offsets or ())
            text = self.local_full_text or ""
        else:
            chapters, headings, text = self.book_chapters_for(path)
        book_name = os.path.splitext(os.path.basename(path))[0]
        out_path = os.path.join(os.path.dirname(path), f"{book_name}.划线笔记.md")
        noted = sum(1 for h in highlights if h.get("note"))
        lines = [f"# {book_name} · 划线笔记", "",
                 f"导出时间：{time.strftime('%Y-%m-%d %H:%M')}　"
                 f"划线 {len(highlights)} 条（带笔记 {noted} 条）、书签 {len(bookmarks)} 个", ""]
        if highlights:
            lines += ["## 划线", ""]
            last_chapter = None
            for hl in highlights:
                chapter, level = self.chapter_title_in(chapters, headings, text,
                                                       int(hl.get("start", 0)))
                chapter = chapter or "正文"
                if chapter != last_chapter:
                    # 目录有几级，导出的标题就有几级（### → #### → #####，最多到 ######）
                    lines += ["#" * min(6, 2 + max(1, level)) + f" {chapter}", ""]
                    last_chapter = chapter
                for line in str(hl.get("text", "")).strip().split("\n"):
                    lines.append("> " + line.strip())
                lines += [">", f"> —— {hl.get('created', '')}", ""]
                if hl.get("note"):
                    lines += [f"**笔记**：{hl['note']}", ""]
        if bookmarks:
            lines += ["## 书签", ""]
            for bm in bookmarks:
                lines.append(f"- {bm.get('chapter') or '正文'} · {bm.get('snippet', '')}"
                             f"　（{bm.get('created', '')}）")
            lines.append("")
        try:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))
            return None
        log_event(f"导出划线笔记: {out_path}")
        QMessageBox.information(self, "导出完成", f"已导出到：\n{out_path}")
        return out_path

    # --- viewport 鼠标交互：划选后浮面板确认 / 点划线出面板 / 中键或 Alt+左键拖窗口 ---
    def buffer_offset_at(self, viewport_pos):
        """viewport 坐标 → 全文字符偏移。"""
        if not (self.is_local_mode and self.local_full_text):
            return None
        return self.local_start_index + self.text_edit.cursorForPosition(viewport_pos).position()

    def clear_text_selection(self):
        cursor = self.text_edit.textCursor()
        if cursor.hasSelection():
            cursor.clearSelection()
            self.text_edit.setTextCursor(cursor)

    def selection_anchor_global(self):
        """划选末端下方一点，作为面板的出场位置。"""
        cursor = self.text_edit.textCursor()
        pos = cursor.selectionEnd() if cursor.hasSelection() else cursor.position()
        probe = QTextCursor(self.text_edit.document())
        probe.setPosition(pos)
        rect = self.text_edit.cursorRect(probe)
        return self.text_edit.viewport().mapToGlobal(QPoint(rect.left(), rect.bottom()))

    def on_viewport_press(self, event):
        if event.button() == Qt.MiddleButton or (event.button() == Qt.LeftButton
                                                 and event.modifiers() & Qt.AltModifier):
            # 正文区已经让给划选了，移动窗口改到这里：中键拖动，或 Alt+左键拖动
            self.filter_drag_origin = event.globalPos()
            self.filter_drag_window_pos = self.pos()
            self.setCursor(Qt.SizeAllCursor)
            self.text_edit.set_pinned_cursor(Qt.SizeAllCursor)
            return True
        if event.button() == Qt.LeftButton:
            # 先把上一轮残留的选中清掉，不然它会被当成一次"新划选"再确认一遍（重复划线就是这么来的）
            self.clear_text_selection()
        if event.button() == Qt.RightButton:
            # 安全文档/背诵模式下不认划线：这两份内容本来就没有任何标注
            hit = None if self._book_veiled() else self.find_highlight_at(self.buffer_offset_at(event.pos()))
            if hit:
                self.show_action_panel("existing", hl=hit,
                                       anchor=self.text_edit.viewport().mapToGlobal(event.pos()))
                return True
        return False

    def on_viewport_move(self, event):
        if self.filter_drag_origin is not None:
            delta = event.globalPos() - self.filter_drag_origin
            self.move(self.filter_drag_window_pos + delta)
            return True
        if self.feed_mode:
            # 列表是"单击就进"，所以鼠标一停在哪条上就该开始取那条（不用等人按下去）
            post = self.feed_post_at(event.pos())
            if post is not None:
                self.feed_warm_soon(post)
        return False

    def on_viewport_release(self, event):
        if self.filter_drag_origin is not None:
            self.filter_drag_origin = None
            self.setCursor(Qt.ArrowCursor)
            self.text_edit.set_pinned_cursor(Qt.ArrowCursor)   # 拖动结束，正文区回箭头
            self.save_window_pos()
            return True
        if self.feed_mode:
            # 社区页：列表单击就进详情、评论单击就折叠/展开（见 feed_click）。划到了字就仍然算"选字复制"，
            # 交给原来的划选路径——工位上想抄一段走，这条不能堵。
            if (event.button() == Qt.LeftButton
                    and not self.text_edit.textCursor().hasSelection()
                    and self.feed_click(event.pos())):
                self.clear_text_selection()   # 点选之后不留光标/残影
                return True
            return False
        if self.review_mode:
            # 背诵时：单击一下（没划到字）＝ 翻面，和 Anki 里点卡片同义；拖选只用来复制
            if event.button() == Qt.LeftButton and not self.text_edit.textCursor().hasSelection():
                self.review_show_answer()
            return False
        if event.button() != Qt.LeftButton or not (self.is_local_mode and self.local_full_text):
            return False
        if self._book_veiled():
            return False   # 安全文档/背诵模式下可以选中、可以复制，但不会划线也不会弹面板
        cursor = self.text_edit.textCursor()
        if cursor.hasSelection():
            # 一律用文档位置取偏移和原文，不用 selectedText（Qt 拿 U+2029 当段落分隔符，长度会对不上）
            ls, le = cursor.selectionStart(), cursor.selectionEnd()
            snippet = self.text_edit.toPlainText()[ls:le]
            if len(snippet.strip()) >= 2:
                # 不直接划线：先浮出面板等确认；滚轮/点别处/按键都不算确认
                self.pending_selection = (self.local_start_index + ls,
                                          self.local_start_index + le, snippet)
                self.show_action_panel("new", anchor=self.selection_anchor_global())
                return False
        # 没选到东西、或只带出一个字/一块空白：都按"单击"办
        # （点的时候手指抖一下会留下一个字的残留选中，不能因此把菜单吞了）
        # 点在注释标记上就先跳过去——它不会同时是高亮，两者不冲突
        if self.follow_reading_link(event.pos()):
            self.clear_text_selection()
            return True
        hit = self.find_highlight_at(self.buffer_offset_at(event.pos()))
        if hit:
            pos = QPoint(event.pos())
            QTimer.singleShot(0, lambda h=hit, p=pos: self.show_action_panel(
                "existing", hl=h, anchor=self.text_edit.viewport().mapToGlobal(p)))
        return False

    def show_action_panel(self, mode, hl=None, anchor=None):
        # 换新面板时不能作废 pending——"新划选"的 pending 是刚设好的（这个坑踩过一次）
        self.dismiss_action_panel(cancelled=False)
        if mode == "existing":
            self.pending_selection = None
        hl = hl or {}
        current = hl.get("color") or self.highlight_default_color
        panel = HighlightActionPanel(self, mode=mode, current_color=current,
                                     has_note=bool(hl.get("note")))
        panel.chosen.connect(lambda key: self.on_panel_action(key, mode, hl))
        panel.cancelled.connect(lambda: self.on_panel_cancelled(panel))
        panel.wheel_scrolled.connect(self.on_panel_wheel)
        self.action_panel = panel
        self.is_popup_open = True

        panel.adjustSize()
        gpos = anchor or QCursor.pos()
        screen = QApplication.screenAt(gpos) or QApplication.primaryScreen()
        avail = screen.availableGeometry()
        x = min(max(gpos.x(), avail.left() + 4), avail.right() - panel.width() - 4)
        y = gpos.y() + 6
        if y + panel.height() > avail.bottom() - 4:
            y = gpos.y() - panel.height() - 10   # 下面放不下就翻到上方
        panel.move(max(avail.left() + 4, x), max(avail.top() + 4, y))
        # 弹层要求窗口是激活的，不然 Qt 会把 popup 立刻收掉（用户刚在这里点过，激活是安全的）
        self.activateWindow()
        panel.show()

    def dismiss_action_panel(self, cancelled=False):
        panel, self.action_panel = self.action_panel, None
        if panel is not None:
            panel.hide()
            panel.deleteLater()
        if cancelled:
            # 不确认：连选中一起清掉，免得那个残留选中下次被当成新划选
            self.pending_selection = None
            self.clear_text_selection()
        if self.action_panel is None:
            self.is_popup_open = False

    def on_panel_cancelled(self, panel=None):
        # 点别处 / Esc / 窗口藏起来 → 面板自己 hide，这里负责收尾
        # 注意要真的销毁控件：只清引用的话，弹层窗口会一个个攒下来（实测踩过）
        # 另外：旧面板 hide 时也会发 cancelled，而且这个 hideEvent 是延迟送达的——等它到的时候
        # self.action_panel 往往已经换成新面板了（刚拖出来的划选）。只认发信号的那个面板，
        # 否则会把新选区连新面板一起清掉：表现就是"划线时好时不好"。
        if panel is not None and panel is not self.action_panel:
            return
        panel = self.action_panel
        self.action_panel = None
        if panel is not None:
            panel.hide()
            panel.deleteLater()
        self.pending_selection = None
        self.clear_text_selection()
        self.is_popup_open = False

    def on_panel_wheel(self, delta):
        """滚轮：视为不确认，但滚轮本身照样滚动（手动把这一下补回去）。"""
        self.dismiss_action_panel(cancelled=True)
        try:
            self._local_wheel_step(delta)
        except Exception:
            pass

    def confirm_pending_highlight(self, color):
        if not self.pending_selection:
            return None
        start, end, text = self.pending_selection
        self.pending_selection = None
        hl = self.create_highlight(start, end, text, color)
        self.highlight_default_color = color
        self.clear_text_selection()
        return hl

    def on_panel_action(self, key, mode, hl):
        if key == "default":
            self.confirm_pending_highlight(self.highlight_default_color)
            self.dismiss_action_panel()
        elif key.startswith("color:"):
            color = key.split(":", 1)[1]
            if mode == "new":
                self.confirm_pending_highlight(color)
                self.dismiss_action_panel()
            else:
                self.set_highlight_color(hl.get("id"), color)
                self.dismiss_action_panel()
        elif key == "note":
            if mode == "new":
                created = self.confirm_pending_highlight(self.highlight_default_color)
                self.dismiss_action_panel()
                if created:
                    self.edit_highlight_note(created["id"])
            else:
                self.dismiss_action_panel()
                self.edit_highlight_note(hl.get("id"))
        elif key == "copy":
            text = (self.pending_selection[2] if (mode == "new" and self.pending_selection)
                    else hl.get("text", ""))
            QApplication.clipboard().setText(text)
            QToolTip.showText(QCursor.pos(), "已复制原文", self)
            self.dismiss_action_panel(cancelled=(mode == "new"))
        elif key == "delete":
            self.dismiss_action_panel()
            self.delete_highlight(hl.get("id"))

    def build_feed_menu(self):
        """社区页的右键菜单。

        为什么要这份菜单：`[` `]` `,` `.` 这三个键**没有地方能看见**——真人反馈"没法切换不同社区"
        就是这个原因（功能一直在，但没人知道键位）。菜单里放同名的两项，另外给两个可以打字搜的
        选择器（来源一共七八个、NGA 的板块有六百多个，菜单塞不下）。
        """
        cmenu = QMenu(self)
        nav = self.feed_nav
        src = self.feed_source()
        copy_action = cmenu.addAction("📋 复制选中文字")
        copy_action.triggered.connect(self.copy_selection)
        copy_action.setEnabled(bool(self.text_edit.textCursor().hasSelection()))
        cmenu.addSeparator()
        # 换社区（来源）
        src_menu = cmenu.addMenu("🌐 换社区（%s）" % self.feed_source_label())
        for i, s in enumerate(self.feed_sources):
            label = getattr(s, "label", "") or getattr(s, "key", "")
            act = src_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(i == self.feed_source_i)
            act.triggered.connect(lambda _=False, idx=i: self.feed_goto_source(idx))
        src_menu.addSeparator()
        src_menu.addAction("◀️ 上一个社区（D）").triggered.connect(
            lambda: self.feed_cycle_source(-1))
        src_menu.addAction("▶️ 下一个社区（C）").triggered.connect(
            lambda: self.feed_cycle_source(1))
        src_menu.addAction("🔍 选一个社区…").triggered.connect(self.feed_source_picker)
        # 搜索（这个社区能不能搜，各家不一样；不能搜的那一项是灰的）
        _can, _why = self.feed_can_search()
        search_act = cmenu.addAction("🔍 搜索这个社区（F）")
        search_act.triggered.connect(self.feed_search_open)
        search_act.setEnabled(_can)
        if not _can and _why:
            search_act.setToolTip(_why)
        # 换板块（栏目）
        try:
            channels = list(src.channels() or []) if src is not None else []
        except Exception:
            channels = []
        cur = nav.channel if nav is not None else ""
        board_menu = cmenu.addMenu("📋 换板块（%s）" % (cur or "—"))
        for ch in channels[:24]:
            act = board_menu.addAction(ch)
            act.setCheckable(True)
            act.setChecked(ch == cur)
            act.triggered.connect(lambda _=False, c=ch: self.feed_goto_channel(c))
        if len(channels) > 24:
            board_menu.addSeparator()
            board_menu.addAction("　…还有 %d 个（用下面的列表搜）" % (len(channels) - 24)).setEnabled(False)
        board_menu.addSeparator()
        board_menu.addAction("◀️ 上一个板块（Shift+F）").triggered.connect(
            lambda: self.feed_cycle_channel(-1))
        board_menu.addAction("▶️ 下一个板块（V）").triggered.connect(
            lambda: self.feed_cycle_channel(1))
        board_menu.addAction("🔍 选一个板块…").triggered.connect(self.feed_board_picker)
        cmenu.addSeparator()
        cmenu.addAction("🔄 重新拉取（R）").triggered.connect(self.feed_reload)
        if nav is not None and nav.view == "detail":
            _view_label = self.feed_view_label()
            if _view_label:
                cmenu.addAction(_view_label).triggered.connect(self.feed_toggle_view)
            cmenu.addAction("⬅️ 返回列表（退格）").triggered.connect(self.feed_back)
        cmenu.addAction("↗️ 用浏览器打开原帖（O）").triggered.connect(self.feed_open_original)
        cmenu.addSeparator()
        cmenu.addAction("⚙️ 设置").triggered.connect(self.open_settings)
        cmenu.addAction("❌ 退出社区页（%s）" % (self.config.get("feed_key") or "ctrl+alt+f")).triggered.connect(
            lambda: self.exit_feed_mode(reason="menu"))
        return cmenu

    def build_context_menu(self):
        """右键菜单。安全文档模式下只给中性项：菜单里的"打开本地书籍/导出划线笔记"这类字眼
        本身就是破绽，凑过来看屏幕的人一眼就懂了。"""
        cmenu = QMenu(self)
        if self.feed_mode:
            # 社区页有自己的菜单：换社区/换板块/刷新/回列表/开原帖。
            # 走书页那份菜单会露出"打开本地书籍""导出划线笔记"这些和当前页面无关的项。
            return self.build_feed_menu()
        if self.review_mode:
            # 背诵菜单：也要中性（不出现 "Anki/牌组/评分" 这类字眼），但鼠标路径必须完整——
            # 万一设置里关掉了吞键，或者有人习惯只用鼠标，也能翻面、评分、退出。
            s = self.review_session or {}
            if s.get("shown"):
                for btn in (s.get("card") or {}).get("buttons") or [1, 2, 3, 4]:
                    cmenu.addAction(f"　{btn}　").triggered.connect(
                        lambda _=False, b=btn: self.review_grade_button(b))
            else:
                cmenu.addAction("　翻面　").triggered.connect(self.review_show_answer)
            cmenu.addSeparator()
            cmenu.addAction("　重放音频　").triggered.connect(self.review_play_audio)
            cmenu.addAction("　撤销　").triggered.connect(self.review_undo)
            cmenu.addSeparator()
            copy_action = cmenu.addAction("📋 复制选中文字")
            copy_action.triggered.connect(self.copy_selection)
            copy_action.setEnabled(bool(self.text_edit.textCursor().hasSelection()))
            cmenu.addSeparator()
            cmenu.addAction("　收起卡片　").triggered.connect(
                lambda: self.exit_review_mode(reason="menu"))
            cmenu.addAction("⚙️ 设置").triggered.connect(self.open_settings)
            cmenu.addSeparator()
            cmenu.addAction("❌ 退出").triggered.connect(self.quit_app)
            return cmenu
        if self._book_veiled():
            copy_action = cmenu.addAction("📋 复制选中文字")
            copy_action.triggered.connect(self.copy_selection)
            copy_action.setEnabled(bool(self.text_edit.textCursor().hasSelection()))
            cmenu.addSeparator()
            cmenu.addAction("⚙️ 设置").triggered.connect(self.open_settings)
            cmenu.addSeparator()
            cmenu.addAction("❌ 退出").triggered.connect(self.quit_app)
            return cmenu
        cmenu.addAction("📚 本地书架").triggered.connect(self.open_local_shelf)
        cmenu.addAction("📂 打开本地书籍 (TXT/EPUB)").triggered.connect(self.open_local_file_dialog)
        cmenu.addAction("🃏 隐形背诵（Anki 卡片）").triggered.connect(self.toggle_review_mode)
        cmenu.addAction("🌐 社区统一流（知乎/V2EX/微博…）").triggered.connect(self.toggle_feed_mode)
        marks_action = cmenu.addAction("📑 目录 / 书签 / 划线 (Ctrl+L)")
        marks_action.triggered.connect(lambda: self.open_reading_marks(0))
        marks_action.setEnabled(bool(self.is_local_mode))
        mark_here = cmenu.addAction("🔖 收藏本页 / 取消书签 (Ctrl+B)")
        mark_here.triggered.connect(self.toggle_bookmark)
        mark_here.setEnabled(bool(self.is_local_mode))
        stats_action = cmenu.addAction("📊 阅读统计")
        stats_action.triggered.connect(lambda: self.open_reading_stats())
        stats_action.setEnabled(bool(self.is_local_mode))
        copy_action = cmenu.addAction("📋 复制选中文字")
        copy_action.triggered.connect(self.copy_selection)
        copy_action.setEnabled(bool(self.text_edit.textCursor().hasSelection()))
        cmenu.addSeparator()
        # 托盘图标在 Windows 会缩进"隐藏的图标"里，光靠托盘不好找；书页右键这条是熟路。
        sync_action = cmenu.addAction("☁️ 云端同步…")
        sync_action.triggered.connect(self.open_sync_dialog)
        sync_action.setEnabled(bool(SYNC_OK))
        cmenu.addAction("⚙️ 设置").triggered.connect(self.open_settings)
        cmenu.addSeparator()
        cmenu.addAction("❌ 退出").triggered.connect(self.quit_app)
        return cmenu

    def contextMenuEvent(self, event):
        cmenu = self.build_context_menu()
        modernize_menu(cmenu)
        cmenu.exec_(self.mapToGlobal(event.pos()))
        cmenu.deleteLater()   # 菜单挂在窗口上，不销毁会一次右键攒一个

    def copy_selection(self):
        cursor = self.text_edit.textCursor()
        if cursor.hasSelection():
            QApplication.clipboard().setText(cursor.selectedText().replace("\u2029", "\n"))
            QToolTip.showText(QCursor.pos(), "已复制选中文字", self)

    def open_reading_stats(self, book=None, use_current=True, activate=True):
        """阅读统计的入口（右键菜单 / 书架共用）。

        use_current=True（右键菜单那条路）：没指定书就看**当前打开这本**；
        use_current=False（书架）：没选书就是**全部书籍**——两边要的不一样。
        activate=False（偷瞄里的 e）：不激活显示，焦点留在你正在用的窗口。
        """
        if self._book_veiled():
            return None
        if book is None and use_current and self.is_local_mode and self.local_file_path:
            key = self.book_key() or ""
            path_key = os.path.normcase(os.path.abspath(self.local_file_path))
            for row in (self.shelf_books() or []):
                try:
                    if os.path.normcase(os.path.abspath(row.get("path") or "")) == path_key:
                        book = row
                        break
                except Exception:
                    continue
            if book is None:
                book = {"key": key, "path": self.local_file_path,
                        "title": os.path.splitext(os.path.basename(self.local_file_path))[0],
                        "pos": int(self.local_start_index or 0),
                        "total": len(self.local_full_text or "")}
        if self.sync_configured():
            self.sync_now(reason="打开阅读统计")
        old = getattr(self, "stats_dialog", None)
        if old is not None and not self._panel_alive(old):
            self._drop_dialog(old)      # 关掉后残留 / 已经删掉的旧统计窗，别攒着
        dlg = ReadingStatsDialog(self, book=book)
        dlg.installEventFilter(self)
        self.stats_dialog = dlg        # 留个引用，别让 Python 把它回收了
        if not activate:
            # 偷瞄里唤起：不抢焦点，不然"不打破 ce 状态"就破在 show 这一下
            dlg.setAttribute(Qt.WA_ShowWithoutActivating)
        dlg.show()
        return dlg

    def open_local_toc(self):
        # 老入口保留，直接开三合一的目录页
        self.open_reading_marks(0)

    def apply_feed_sources(self):
        """设置里改了"哪些来源生效"：就地重建来源列表，**保住当前这个来源**。

        不重载整本书、也不退出社区页；只是把 `feed_sources` 换一份新的。
        当前那个来源要是被关掉了，就落到第一个（混流）；正在看社区页的话重新拉一页。
        """
        if not FEED_OK:
            return
        try:
            cur = getattr(self.feed_source(), "key", "")
        except Exception:
            cur = ""
        _seen_before = self.config.get("feed_sources_seen")
        try:
            self.feed_sources = feed_mod.build_sources(
                os.path.join(RES_DIR, "feed_demo"),
                cache_root=os.path.join(APP_DIR, "cache", "feed"),
                config=self.config, log=log_event)
        except Exception as exc:
            log_event("重建社区来源失败: %s" % exc)
            return
        if self.config.get("feed_sources_seen") != _seen_before:
            try:
                self.save_config()
            except Exception as exc:
                log_event("补新来源后存配置失败: %s" % exc)
        keys = [getattr(src, "key", "") for src in self.feed_sources]
        self.feed_source_i = keys.index(cur) if cur in keys else 0
        self._feed_memo.clear()
        self._feed_sig = None
        if self.feed_mode and self.feed_nav is not None:
            self.feed_nav.reset()
            self.feed_nav.channel = self.feed_first_channel()
            self.render_feed()
            self.feed_load("list")
        log_event("社区来源：%d 个（当前 %s）" % (len(self.feed_sources),
                                                getattr(self.feed_source(), "key", "")))

    # ================= 云端同步（这里只接线，干活的全在 sync_engine.py）=================
    # 三条不可破的规矩（改这段代码前先读）：
    #   1. 后台线程绝不碰 self.config / self.annotations / self.stats_data，也不写盘：
    #      它只把合并结果发到主线程，由主线程写回内存再调应用自己的保存函数；
    #   2. 合并结果只能"多"不能"少"，本地文件永远是真相（远端不会反向覆盖本机文件）；
    #   3. 同步永远不许卡住界面：连接 20 秒超时、失败退避、整轮都在后台线程里。

    def sync_conf(self):
        """这台机器的同步设置。缺了补默认值，别让调用处到处判空。"""
        conf = self.config.get("sync")
        if not isinstance(conf, dict):
            conf = {}
            self.config["sync"] = conf
        for key, val in (DEFAULT_CONFIG.get("sync") or {}).items():
            conf.setdefault(key, val)
        return conf

    def sync_configured(self):
        """开关开着、地址和 token 都填了，才算"能用"。"""
        if not SYNC_OK:
            return False
        if os.environ.get("STEALTHREADER_SYNC") == "0":
            return False        # 探针/调试用：彻底不联网（探针跑假账本，别把假数据并进真云端）
        conf = self.sync_conf()
        return (bool(conf.get("enabled"))
                and bool(str(conf.get("base_url") or "").strip())
                and bool(str(conf.get("token") or "").strip()))

    def sync_device_name(self):
        name = str(self.sync_conf().get("device") or "").strip()
        if name:
            return name
        try:
            import socket as _socket
            name = _socket.gethostname()
        except Exception:
            name = ""
        return (name or "pc")[:40]

    def sync_kick(self, reason="change", delay_ms=None):
        """有改动 → 安排一轮同步。防抖 + 限速，翻页翻得再凶也不会把网络打满。"""
        if not getattr(self, "_sync_ready", False) or getattr(self, "_sync_applying", False):
            return
        if not self.sync_configured() or not self.sync_conf().get("auto", True):
            return
        if delay_ms is None:
            delay_ms = {"config": 6000, "annotations": 4000, "stats": 15000,
                        "cookies": 4000}.get(reason, 6000)
        wait = max(0.0, self._sync_last_fire + SYNC_MIN_GAP_SEC - time.time())
        self._sync_timer.start(int(max(delay_ms / 1000.0, wait) * 1000))

    def sync_snapshot(self):
        """主线程此刻内存里的数据副本（深拷贝，交给后台线程随便用）。"""
        import copy
        book_paths = []
        if self.sync_conf().get("books"):
            try:
                book_paths = list(list_book_files(self.shelf_dir()))
            except Exception:
                book_paths = []
            for path in list((self.config.get("local_book_positions") or {}).keys()):
                if path not in book_paths and os.path.isfile(path):
                    book_paths.append(path)
        cookies, cookies_ok = {}, False
        try:
            import feed_sources as _fs
            path = _fs.auth_path()
            cookies_ok = os.path.isfile(path)          # 文件在 = 这次读到的空就是"真清空了"
            cookies = _fs.load_auth(path)
        except Exception:
            cookies, cookies_ok = {}, False
        return {"config": copy.deepcopy(self.config),
                "annotations": copy.deepcopy(self.annotations),
                "stats": copy.deepcopy(self.stats_data),
                "cookies": copy.deepcopy(cookies),
                "cookies_ok": cookies_ok,
                "book_paths": book_paths}

    def _sync_ensure_worker(self):
        if not SYNC_OK:
            return None
        worker = self._sync_worker
        if worker is not None and worker.is_alive():
            return worker
        conf = self.sync_conf()
        try:
            worker = syncer.SyncWorker(
                base_url=str(conf.get("base_url") or "").strip(),
                token=str(conf.get("token") or "").strip(),
                device_name=self.sync_device_name(),
                state_path=sync_state_path(),
                apply_cb=self.sync_applied_signal.emit,
                log=log_event,
                books=bool(conf.get("books")),
                cookies=bool(conf.get("cookies", True)),
                state=syncer.read_json(sync_state_path(), {}),
                index_fn=book_char_index)
            worker.start()
        except Exception as e:
            log_event("同步线程起不来：%s" % e)
            return None
        self._sync_worker = worker
        return worker

    def _sync_boot(self):
        """起来几秒后的第一次：只跑一轮，把两边并一下。"""
        if not self.sync_configured():
            return
        self._sync_ready = True
        self.sync_now(reason="启动")
        try:
            self._sync_pull.start()
        except Exception:
            pass

    def sync_now(self, reason="手动"):
        """立刻同步一轮（托盘里点、对话框里点、启动时）。"""
        if not self.sync_configured():
            self.sync_status_signal.emit({"ok": False, "error": "还没启用，或地址/token 没填",
                                          "at": time.time()})
            return False
        worker = self._sync_ensure_worker()
        if worker is None:
            return False
        self._sync_last_fire = time.time()
        try:
            worker.request(self.sync_snapshot(), reason)
        except Exception as e:
            log_event("同步请求失败：%s" % e)
            return False
        self.sync_status_signal.emit({"ok": True, "pending": True, "at": time.time()})
        return True

    def _sync_periodic(self):
        """每 5 分钟一轮：没改动也要问，网页端刚推上来的进度得靠这个收进来。

        这一轮**不受「改了就自动同步」开关影响**（那个开关管的是"一改动就催一轮"的即时同步）：
        它只按固定节拍跑，一轮里远端 rev 没变就只发一个 manifest，本地没变就不会 PUT
        （见 sync_engine._sync_kind），闲着的时候几乎不花流量。
        """
        if not self.sync_configured() or getattr(self, "_sync_applying", False):
            return
        if getattr(self, "_sync_timer", None) is not None and self._sync_timer.isActive():
            self._sync_timer.stop()      # 本地 15 分钟写入防抖不能挡住手机进度的接收
        self._sync_fire()

    def _sync_fire(self):
        """防抖计时到了：真跑一轮。"""
        if not self.sync_configured():
            return
        worker = self._sync_ensure_worker()
        if worker is None:
            return
        self._sync_last_fire = time.time()
        try:
            worker.request(self.sync_snapshot(), "自动")
        except Exception as e:
            log_event("同步请求失败：%s" % e)

    def _on_sync_status(self, info):
        """后台线程回的"这一轮怎么样"：记日志、留给界面看。不弹窗，别打断阅读。"""
        info = info or {}
        self._sync_last_status = dict(info)
        if info.get("pending"):
            return                      # 只是排上了，等真跑完再记一行
        if not info.get("ok"):
            log_event("同步失败：%s" % (info.get("error") or "?"))
            return
        calls = info.get("calls") or {}
        used = sum(int(calls.get(k) or 0) for k in ("GET", "PUT", "POST"))
        log_event("同步完成：%s（%d 个请求：GET %d / PUT %d）" % (
            ", ".join(info.get("kinds") or []) or "无变化", used,
            int(calls.get("GET") or 0), int(calls.get("PUT") or 0)))

    def _apply_synced_cookies(self, payload):
        """把合并后的 Cookie 写进 feed_auth.json（其它键原样保留，清空的按 drop 删）。

        返回"真的改了没有"——没改就不写盘，不给 feed_auth.json 制造无谓的 mtime 变化。
        """
        try:
            import feed_sources as fs
        except Exception:
            return False
        keep = dict((payload or {}).get("set") or {})
        drop = list((payload or {}).get("drop") or [])
        path = fs.auth_path()
        cur = fs.load_auth(path)
        before = json.dumps(cur, ensure_ascii=False, sort_keys=True)
        for key in drop:
            cur.pop(key, None)
        for key, row in keep.items():
            if not isinstance(row, dict):
                continue
            old = cur.get(key) if isinstance(cur.get(key), dict) else {}
            merged = dict(old)
            merged["cookie"] = str(row.get("cookie") or "")
            if row.get("user_agent"):
                merged["user_agent"] = row["user_agent"]
            if not merged["cookie"].strip():
                cur.pop(key, None)
            else:
                cur[key] = merged
        after = json.dumps(cur, ensure_ascii=False, sort_keys=True)
        if after == before:
            return False
        fs.save_auth(path, cur)
        log_event("同步：Cookie 写回 feed_auth.json（%d 条）" % len(keep))
        return True

    def refresh_feed_auth(self):
        """Cookie 变了之后，把已经建好的来源对象里的登录态也换掉（不用重启程序）。"""
        try:
            import feed_sources as fs
            auth = fs.load_auth(fs.auth_path())
        except Exception:
            return
        for src in (self.feed_sources or []):
            key = getattr(src, "key", "")
            cred = auth.get(key) if isinstance(auth.get(key), dict) else {}
            http = getattr(src, "http", None)
            if http is not None:
                try:
                    http.cookies = fs._cookies_from(cred.get("cookie"))
                    if cred.get("user_agent"):
                        http.headers["User-Agent"] = cred["user_agent"]
                    http._sess = None            # 丢掉旧会话，别把旧 Cookie 又带上
                except Exception:
                    pass
            try:
                src.auth = dict(cred)
            except Exception:
                pass

    def _on_sync_applied(self, payload):
        """后台线程并完的结果 → 主线程写回内存 + 存盘（绝不在别的线程里改这些对象）。"""
        if not isinstance(payload, dict):
            return
        kinds = payload.get("kinds") or {}
        notes = payload.get("notes") or []
        if not kinds:
            return
        self._stash_book_pos()           # 先保住后台同步期间电脑上新读的位置
        self._sync_applying = True
        try:
            if "progress" in kinds:
                prog = kinds["progress"] or {}
                positions = dict(prog.get("local_book_positions") or {})
                times = dict(prog.get("local_book_times") or {})
                for path, pos in (self.config.get("local_book_positions") or {}).items():
                    local_at = (self.config.get("local_book_times") or {}).get(path, 0)
                    if path not in positions or local_at > times.get(path, 0):
                        positions[path], times[path] = pos, local_at
                prog = {**prog, "local_book_positions": positions, "local_book_times": times}
                for key in ("local_book_positions", "local_book_totals",
                            "local_book_times", "local_book_hidden"):
                    if key in prog:
                        self.config[key] = prog[key]
                path = getattr(self, "local_file_path", "")
                key = self.book_pos_key(path) if path else ""
                if (key in positions and getattr(self, "is_local_mode", False)
                        and self.local_full_text and not self._book_veiled() and prog.get("_schema_ok", True)):
                    target = min(max(0, int(positions[key])), len(self.local_full_text) - 1)
                    self.config["last_local_pos"] = target
                    if target != self.current_top_offset():
                        self.repage_to(target)
                    if self.stats_session:
                        self.stats_session["pos"] = target
            if "annotations" in kinds:
                fresh = kinds["annotations"]
                if isinstance(fresh, dict):
                    self.annotations.clear()
                    self.annotations.update(fresh)
                    self.persist_annotations()
            if "stats" in kinds:
                fresh = kinds["stats"]
                if isinstance(fresh, dict):
                    if SYNC_OK:
                        fresh, _ = syncer.merge_stats(self.stats_data, fresh)
                    self.stats_data.clear()
                    self.stats_data.update(fresh)
                    self._stats_commit()
            cookies_changed = False
            if "cookies" in kinds:
                try:
                    cookies_changed = self._apply_synced_cookies(kinds["cookies"] or {})
                except Exception as e:
                    log_event("同步写回 Cookie 失败：%s" % e)
            if "progress" in kinds:
                self.save_config()
            if cookies_changed:
                self.refresh_feed_auth()
            shelf = getattr(self, "shelf_dialog", None)
            if self._panel_alive(shelf):
                shelf.refresh_from_config()
            stats = getattr(self, "stats_dialog", None)
            if self._panel_alive(stats):
                if stats.book:
                    key = stats._book_key()
                    stats.book["pos"] = (self.config.get("local_book_positions") or {}).get(key, stats.book.get("pos", 0))
                stats.refresh()
        except Exception as e:
            log_event("同步写回失败：%s" % e)
        finally:
            self._sync_applying = False
        for note in notes:
            log_event("同步：%s" % note)
        self.sync_status_signal.emit({"ok": True, "at": time.time(),
                                      "kinds": sorted(kinds.keys()),
                                      "notes": notes,
                                      "calls": payload.get("calls") or {},
                                      "skipped": payload.get("skipped")})

    def sync_status_text(self):
        """给界面/托盘看的一句话状态。"""
        if not SYNC_OK:
            return SYNC_IMPORT_HINT or "同步模块没加载"
        conf = self.sync_conf()
        if not conf.get("enabled"):
            return "未启用"
        if not self.sync_configured():
            return "还没填地址或 token"
        worker = self._sync_worker
        if worker is None:
            return "等第一次同步"
        res = getattr(worker, "last_result", {}) or {}
        if res.get("error"):
            return "上次失败：%s" % res["error"]
        state = getattr(worker, "state", {}) or {}
        ok_at = float(state.get("last_ok_at") or 0)
        if not ok_at:
            return "还没成功过"
        return "上次成功 %s" % time.strftime("%m-%d %H:%M", time.localtime(ok_at))

    def stop_sync(self):
        """退出前把线程收掉，顺手把状态落盘（rev 留着下次用）。"""
        try:
            if getattr(self, "_sync_timer", None) is not None:
                self._sync_timer.stop()
            if getattr(self, "_sync_pull", None) is not None:
                self._sync_pull.stop()
        except Exception:
            pass
        worker = getattr(self, "_sync_worker", None)
        self._sync_worker = None
        if worker is not None:
            try:
                worker.stop()
                worker.save_state()
            except Exception:
                pass

    def open_sync_dialog(self):
        """托盘里的「云端同步…」：开关、地址、token、书文件、立即同步、状态。"""
        if not SYNC_OK:
            QMessageBox.warning(self, "云端同步", SYNC_IMPORT_HINT or "同步模块没加载")
            return
        conf = self.sync_conf()
        dialog = QDialog(self)
        dialog.setWindowTitle("云端同步")
        keep_above_page(dialog)
        dialog.setMinimumWidth(520)
        form = QFormLayout(dialog)
        desc = QLabel("把进度、划线书签、阅读统计和各站登录 Cookie 同步到 Cloudflare。\n"
                      "**设置（字体/字号/快捷键/配色）不同步**——那是每台机器自己的事。\n"
                      "只合并不覆盖：云端只会让本机变多，不会让本机变少。", dialog)
        desc.setWordWrap(True)
        form.addRow(desc)

        enabled = QCheckBox("启用（关掉就完全不联网）", dialog)
        enabled.setChecked(bool(conf.get("enabled")))
        form.addRow(enabled)

        url_edit = QLineEdit(str(conf.get("base_url") or ""), dialog)
        url_edit.setPlaceholderText("https://sync.example.com")
        form.addRow("地址：", url_edit)

        token_row = QHBoxLayout()
        token_edit = QLineEdit(str(conf.get("token") or ""), dialog)
        token_edit.setEchoMode(QLineEdit.Password)
        token_edit.setPlaceholderText("和 Worker 里 SYNC_TOKEN 一致")
        show_btn = QPushButton("显示", dialog)
        show_btn.setCheckable(True)
        show_btn.toggled.connect(lambda on: token_edit.setEchoMode(
            QLineEdit.Normal if on else QLineEdit.Password))
        token_row.addWidget(token_edit)
        token_row.addWidget(show_btn)
        form.addRow("Token：", token_row)

        books = QCheckBox("书文件也一起传（按内容去重，第一次会慢）", dialog)
        books.setChecked(bool(conf.get("books")))
        form.addRow(books)

        cookies = QCheckBox("各站登录 Cookie 也一起同步（换台机器不用重贴）", dialog)
        cookies.setChecked(bool(conf.get("cookies", True)))
        form.addRow(cookies)

        auto = QCheckBox("有改动就自动同步", dialog)
        auto.setChecked(bool(conf.get("auto", True)))
        form.addRow(auto)

        status = QLabel(self.sync_status_text(), dialog)
        status.setWordWrap(True)
        form.addRow("状态：", status)

        row = QHBoxLayout()
        test_btn = QPushButton("测试连接", dialog)
        now_btn = QPushButton("立即同步", dialog)
        pull_btn = QPushButton("从云端补齐书", dialog)
        close_btn = QPushButton("关闭", dialog)
        row.addWidget(test_btn)
        row.addWidget(now_btn)
        row.addWidget(pull_btn)
        row.addStretch(1)
        row.addWidget(close_btn)
        form.addRow(row)

        def _save_conf():
            conf["enabled"] = enabled.isChecked()
            conf["base_url"] = url_edit.text().strip()
            conf["token"] = token_edit.text().strip()
            conf["books"] = books.isChecked()
            conf["cookies"] = cookies.isChecked()
            conf["auto"] = auto.isChecked()
            self.save_config()

        def _test():
            _save_conf()
            address = str(conf.get("base_url") or "").strip()
            token = str(conf.get("token") or "").strip()
            if not address or not token:
                status.setText("地址和 token 都要填")
                return
            status.setText("正在连…")
            QApplication.processEvents()

            def work():
                result = {"ok": False, "error": ""}
                try:
                    client = syncer.SyncClient(address, token)
                    info = client.ping()
                    result = {"ok": True, "latency": info.get("latency_ms")}
                    client.close()
                except Exception as e:
                    result = {"ok": False, "error": str(e)}
                self.sync_status_signal.emit(dict(result, test=True))

            import threading
            threading.Thread(target=work, daemon=True).start()

        def _now():
            _save_conf()
            if self.sync_now(reason="手动"):
                status.setText("已排上，稍等几秒")
            else:
                status.setText(self.sync_status_text())

        def _pull():
            """云端有、本机没有的书下到书架目录（要用户点了才动磁盘）。"""
            _save_conf()
            address = str(conf.get("base_url") or "").strip()
            token = str(conf.get("token") or "").strip()
            if not address or not token:
                status.setText("地址和 token 都要填")
                return
            dest_dir = self.shelf_dir()
            status.setText("正在数云端有哪些书…")
            QApplication.processEvents()

            def work():
                try:
                    client = syncer.SyncClient(address, token)
                    # "本机已有"要把书架目录和进度表里记着的书都算上：
                    # 书平常放在下载目录，只数书架子目录会把 19 MB 全部重下一遍。
                    paths = list_book_files(dest_dir)
                    paths += [p for p in (self.config.get("local_book_positions") or {})
                              if os.path.isfile(p)]
                    local = set()
                    for path in paths:
                        try:
                            local.add(syncer._hash_file(path))
                        except OSError:
                            pass
                    res = syncer.pull_books(client, dest_dir, local, log=log_event)
                    client.close()
                    self.sync_status_signal.emit({"pull": True, "ok": True, "result": res})
                except Exception as e:
                    self.sync_status_signal.emit({"pull": True, "ok": False, "error": str(e)})

            import threading
            threading.Thread(target=work, daemon=True).start()

        def _on_status(info):
            info = info or {}
            if info.get("pull"):
                if info.get("ok"):
                    res = info.get("result") or {}
                    extra = "，%d 本失败" % len(res.get("failed") or []) if res.get("failed") else ""
                    status.setText("云端 %d 本：补下 %d 本，本机已有 %d 本%s" % (
                        res.get("remote") or 0, res.get("downloaded") or 0,
                        res.get("skipped") or 0, extra))
                else:
                    status.setText("拉书失败：%s" % info.get("error"))
                return
            if info.get("test"):
                status.setText("连上了，%s ms" % info.get("latency") if info.get("ok")
                               else "连不上：%s" % info.get("error"))
            elif info.get("error"):
                status.setText("上次失败：%s" % info["error"])
            else:
                status.setText(self.sync_status_text())

        test_btn.clicked.connect(_test)
        now_btn.clicked.connect(_now)
        pull_btn.clicked.connect(_pull)
        close_btn.clicked.connect(dialog.accept)
        self.sync_status_signal.connect(_on_status)
        was_auto = self._sync_ready
        try:
            dialog.exec_()
        finally:
            _save_conf()
            try:
                self.sync_status_signal.disconnect(_on_status)
            except Exception:
                pass
            dialog.deleteLater()
            self._sync_ready = was_auto or self.sync_configured()

    def open_settings(self):
        self.is_settings_open = True
        was_auto = self.config.get("auto_mode")
        if was_auto:
            self.content_frame.set_mode(False)
            self.setWindowOpacity(0.95)
            self.content_frame.setStyleSheet(f"background-color: {self.config['bg_color']};")

        dialog = SettingsDialog(self.config, self)
        self.settings_dialog = dialog          # 设置窗开着时按实色键，勾选要跟着走

        if dialog.exec_() == QDialog.Accepted:
            self.config = dialog.config
            self.save_config()
            self.apply_style()
            self.apply_feed_sources()
            self.refresh_hotkeys()
        else:
            self.apply_style()

        self.settings_dialog = None
        self.is_settings_open = False
        self.showNormal()
        self.activateWindow()

    def keyPressEvent(self, event):
        key = event.key()
        # 「单键」只在**纯按**时生效：按着 Ctrl/Alt/Win 的是组合键/热键，不是页面按键。
        # 全局热键（keyboard 库）的回调不吞按键，所以 `ctrl+alt+f`（社区）落到窗口里
        # 就变成 f=上一个板块 顺带又执行一次，`ctrl+e`（偷瞄）还会顺带翻一次图；
        # 真人 2026-10-22 报的就是这个。Shift 不算：shift+字母仍然是那个字母。
        plain = not bool(event.modifiers() & (Qt.ControlModifier | Qt.AltModifier
                                              | Qt.MetaModifier))
        if self.feed_mode:
            # 社区页的键全在 on_feed_key 里；这里吃掉没处理的键，别让书页那套切页逻辑
            # 把社区流当成书来翻（两者是不同页面，滚动方式也不一样）
            if plain and self.on_feed_key(
                    key, shift=bool(event.modifiers() & Qt.ShiftModifier)):
                event.accept()
            return
        if self.review_mode and not self.safe_mode:
            if not plain:
                return
            # 卡片页的交互键 = **窗口内**（和书页完全同一套机制）：只有窗口是当前活动窗口
            # 时才响应。在这之前这套键走的是全局低级钩子，你在别的软件里打字按到 1-4
            # 会把卡片直接评掉——那条路已经删掉了。
            name = REVIEW_KEY_FROM_QT.get(key)
            if name is not None:
                self.on_review_key(name)
                event.accept()
                return
            # 其余方向键/翻页键滚的是卡片自己（卡片可能比窗口高），不翻书页
            sb = self.text_edit.verticalScrollBar()
            page = max(1, self.text_edit.viewport().height())
            if key in [Qt.Key_Right, Qt.Key_Down, Qt.Key_PageDown]:
                sb.setValue(min(sb.maximum(), sb.value() + page))
            elif key in [Qt.Key_Left, Qt.Key_Up, Qt.Key_PageUp]:
                sb.setValue(max(sb.minimum(), sb.value() - page))
            return
        if not plain:
            return
        if key in (Qt.Key_Down, Qt.Key_Up):
            # 上下箭头 = 逐行滚动（行数可调），和滚轮一个手感；
            # 整页翻留给空格/PageDown/PageUp/左右箭头
            self.scroll_lines(1 if key == Qt.Key_Down else -1)
        # 真人 2026-11-05：「阅读页 d c 上下翻页，和左右箭头同」。
        # d = 往下翻（= →，page_down 的直觉），c = 往上翻（= ←）。
        # 注意方向：一开始我按"c 下、d 上"接的，真人当场发现往回翻、没有那两行
        # 重叠痕迹（往回翻本来就不重叠）——所以 d 才是下翻。
        elif key in [Qt.Key_Right, Qt.Key_Space, Qt.Key_PageDown, Qt.Key_D]:
            self.scroll_page(1)
        elif key in [Qt.Key_Left, Qt.Key_PageUp, Qt.Key_C]:
            self.scroll_page(-1)
        elif key == Qt.Key_E:
            # e：唤起/收起阅读统计（右键菜单那个 📊，不用再点菜单）
            self.toggle_stats_panel_window()
        elif key == Qt.Key_T:
            # t：唤起/收起 目录/书签/划线（非模态，能边看书边翻）
            self.toggle_marks_panel_window()
        elif key == Qt.Key_Escape:
            # Esc：统计/目录窗口开着就收掉（没开就不动——书页 Esc 本来没别的含义）
            self.close_stats_or_marks_panel()

    def hideEvent(self, event):
        self._stats_flush("窗口收起")
        super().hideEvent(event)

    def closeEvent(self, event):
        self._stats_flush("关窗口")
        self.stop_sync()          # 先停同步线程（它退出前会把 rev 落盘）
        self.exit_peek("close")  # 窗口关了必须先卸全局钩子，再走保存
        if self.review_mode:
            self.exit_review_mode(reason="close")   # 关窗口＝整套收起（只想藏卡片用 Ctrl+D）
        if self.feed_mode:
            self.exit_feed_mode(reason="close")     # 社区页也收起：书页按快照回来
        self.shutdown_anki()     # X 关窗是最常用的退出方式：这里也必须把后台线程停干净
        self.dismiss_action_panel(cancelled=True)
        self.save_window_pos()
        if self.is_local_mode and not self._book_veiled():
            self.config["last_local_pos"] = self.current_top_offset()   # 视口顶那一行，不是页首
            self.save_config()
        super().closeEvent(event)

    def restart_on_unlock(self):
        """解锁（或登录）之后静默重启自己，窗口保持隐藏。

        几道闸门：配置里关了就不做（`restart_on_unlock`）；二十秒内只重启一次（解锁通知会成串
        来）；有弹窗开着、或者正在隐形背诵（重启会惊动 Anki 窗口）就跳过，并在日志里写清原因。
        """
        try:
            if not self.config.get("restart_on_unlock", True):
                return
            if time.time() - getattr(self, "_last_unlock_restart", 0.0) < 20.0:
                return
            if QApplication.activeModalWidget() is not None:
                log_event("有弹窗开着，这次解锁不重启")
                return
            if self.review_mode:
                log_event("正在隐形背诵，这次解锁不重启（免得惊动 Anki 窗口）")
                return
            self._last_unlock_restart = time.time()
            self.restart_app(hidden=True, reason="解锁")
        except Exception as e:
            log_event(f"解锁重启失败: {e}")

    def save_before_restart(self):
        """重新启动前把"人看得见的状态"钉住：阅读进度、窗口位置、当前模式。

        和"老板键收起"那条路是同一套（收起来就是把**视口顶那一行**记成进度，而不是本页页首），
        只是不隐藏窗口。安全文档 / Anki 卡片 / 社区页的坐标不是书的位置，`_book_veiled()` 挡掉。
        """
        try:
            if self.feed_mode:
                self.exit_feed_mode(reason="restart")
            if self.is_local_mode and not self._book_veiled():
                self.config["last_local_pos"] = self.current_top_offset()
            self.save_window_pos()
            self.save_config()
            log_event("重启前已记下进度 %s、窗口位置 %s"
                      % (self.config.get("last_local_pos"),
                         (self.config.get("win_x"), self.config.get("win_y"))))
        except Exception as e:
            log_event(f"重启前保存失败: {e}")

    def restart_app(self, hidden=False, reason=""):
        """重新启动：起一个新进程，等它接上后自己退出。

        `hidden=True` 时新进程起来不露脸（解锁后台重启用）；托盘菜单点的那次照常显示。

        双开是有害的（两个进程同时响应老板键、互相覆盖阅读进度），所以顺序是：
        存状态 → 放下单实例互斥体 → 起新进程（把本 pid 传过去让它先等我死）→ 自己退出。
        新进程用 `pythonw.exe` 起，不留黑框；`DETACHED_PROCESS` 让它不跟着这个进程一起被收走。
        """
        try:
            log_event("重新启动（%s）" % (reason or "托盘"))
            self.save_before_restart()
            exe = self._restart_exe()
            args = [exe]
            if not getattr(sys, "frozen", False):
                args.append(os.path.join(APP_DIR, "main.py"))
            if hidden:
                args.append("--hidden")
            args.append("--restart-wait")
            args.append(str(os.getpid()))
            release_single_instance_mutex()
            proc = subprocess.Popen(args, cwd=APP_DIR, close_fds=True,
                                    creationflags=0x00000008)      # DETACHED_PROCESS
            self._restart_pid = int(getattr(proc, "pid", 0) or 0)
            log_event("新进程已拉起：%s（%s）" % (" ".join(args[1:]), exe))
        except Exception as e:
            log_event(f"重新启动失败: {e}")
            try:
                # 起不来就重新把互斥体抓回来，别把"只许一个"的保险丢掉
                globals()["_mutex"] = ctypes.windll.kernel32.CreateMutexW(
                    None, False, SINGLE_INSTANCE_MUTEX)
            except Exception:
                pass
            QMessageBox.warning(self, "提示", "重新启动失败：%s" % e)
            return
        QTimer.singleShot(1200, self._finish_restart)

    def _restart_exe(self):
        """重启时用哪个解释器：优先启动器特意挑好的那个，其次同目录的 pythonw，再其次 PATH。

        2026-10-26 真出过一次：`%APPDATA%/WPS 灵犀/python-env` 被换成了半截解压
        （连 `python312.dll` 都没了、pythonw.exe 也消失）。那时 `sys.executable` 指向的
        就是一个已经不存在的 pythonw，`Popen` 报 WinError 2——解锁自动重启、托盘「重新启动」
        全都起不来，人看到的就是「怎么启动不了了」。所以别把命押在一条路径上。
        """
        if getattr(sys, "frozen", False):
            return sys.executable
        cands = []
        env_pyw = os.environ.get("STEALTHREADER_PYW", "")
        if env_pyw:
            cands.append(env_pyw)                       # 启动器挑的那个（run_stealthreader.cmd）
        try:
            cands.append(os.path.join(os.path.dirname(os.path.abspath(sys.executable)),
                                      "pythonw.exe"))
        except Exception:
            pass
        for name in ("pythonw", "python"):
            try:
                hit = shutil.which(name)
            except Exception:
                hit = None
            if hit:
                cands.append(hit)
        cands.append(sys.executable)                    # 兜底：至少还是它
        for c in cands:
            try:
                if c and os.path.isfile(c):
                    return c
            except Exception:
                continue
        return sys.executable

    def _finish_restart(self):
        """新进程活着才退出自己——它要是起不来（改坏了之类），就留在这儿，别把程序弄没了。"""
        pid = int(getattr(self, "_restart_pid", 0) or 0)
        if pid and not _pid_alive(pid):
            log_event("新进程没起来（pid %d），取消这次重新启动" % pid)
            try:
                globals()["_mutex"] = ctypes.windll.kernel32.CreateMutexW(
                    None, False, SINGLE_INSTANCE_MUTEX)
            except Exception:
                pass
            return
        self.quit_app()

    def quit_app(self):
        # 退出前强制保存本地进度（安全文档/背诵/社区模式下不存：那些坐标不是书的进度）
        if self.feed_mode:
            self.exit_feed_mode(reason="quit")
        if self.is_local_mode and not self._book_veiled():
            self.config["last_local_pos"] = self.current_top_offset()
            self.save_config()
        self.save_window_pos()

        self.peek_input_hook.uninstall()  # 钩子泄漏的症状是全系统滚轮发卡，退出必须拆干净
        keyboard.unhook_all()
        self.stop_sync()                  # 同步线程也要停干净，顺带落 rev
        self.shutdown_anki()              # 放 Anki 出来 + 停后台线程（线程没停就退会崩）
        try:
            ctypes.windll.wtsapi32.WTSUnRegisterSessionNotification(int(self.winId()))
        except Exception:
            pass
        QApplication.instance().quit()


if __name__ == '__main__':
    # 单实例：双开会导致两个进程同时响应老板键（看起来像"唤醒不了"），并且互相覆盖
    # config 里的阅读进度（看起来像"进度跳位"）。用命名互斥体挡住第二个进程。
    # 重新启动：老进程可能还要几百毫秒拆钩子、等 Anki 收盘。等它真的走了再抢互斥体，
    # 否则新进程会一头撞在"已经在运行了"的弹窗上。
    _wait_for = parse_restart_wait(sys.argv)
    if _wait_for:
        for _ in range(150):                       # 最多等 15 秒
            if not _pid_alive(_wait_for):
                break
            time.sleep(0.1)

    _mutex, _ok = acquire_single_instance()
    if not _ok:                                     # 等了六秒还是有人拿着
        # 已经在跑：别只弹一句"已经在运行了"就退——人点快捷方式要的是**看见窗口**。
        if signal_wake():
            log_event("单实例：已经有一个在跑，已叫它把窗口亮出来")
            sys.exit(0)
        log_event("单实例：另一个进程一直拿着互斥体，提示后退出")
        ctypes.windll.user32.MessageBoxW(None, "StealthReader 已经在运行了（托盘里）", "提示", 0x40)
        sys.exit(0)

    # 防静默死亡：PyQt5 对槽函数里未处理的异常默认 qFatal 直接杀进程（pythonw 无控制台，
    # 死得无声无息）。装了自定义 excepthook 后 PyQt5 改为只调钩子不杀进程，异常落进日志，
    # 应用继续跑。
    def _unhandled_exc(t, v, tb):
        try:
            log_event("未处理异常:\n" + "".join(traceback.format_exception(t, v, tb))[-900:])
        except Exception:
            pass
    sys.excepthook = _unhandled_exc

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    # 自带字体（可选）：<程序目录>/fonts/*.ttf 私有加载，不动系统字体表
    try:
        _fonts = load_bundled_fonts()
        if _fonts:
            log_event("自带字体已加载：%s" % "、".join(_fonts))
        else:
            log_event("自带字体：fonts/ 里没有可加载的字体（不影响启动）")
    except Exception as _font_err:
        log_event("自带字体加载失败：%s" % _font_err)
    ex = StealthReader()
    # 启动时把"配置要的字体"和"实际用上的字体"都写进日志：字体没装时 Qt 是静默替换的，
    # 不写这一行，人只能凭"看着像宋体"猜。
    try:
        log_event("阅读字体：配置「%s」→ 实际「%s」（字号 %spx，单位像素）" % (
            ex.config.get("font_family"), ex._book_font().family(),
            ex.book_font_px()))
    except Exception as _font_log_err:
        log_event("阅读字体：写日志失败 %s" % _font_log_err)
    _hidden = parse_hidden_flag(sys.argv)
    if not _hidden:
        ex.show()
        # 启动恢复位置后校验一次：窗口可能被存到了已经不存在的显示器坐标上
        QTimer.singleShot(400, ex.ensure_on_screen)
    # 日志照实写：只说自己知道的事——这次起来是隐藏的，别替用户认定"为什么隐藏"
    log_event("应用启动" + ("（起来后保持隐藏）" if _hidden else ""))
    # 顺带记下这次是哪个解释器跑起来的：2026-10-26 灵犀的 python-env 被换掉那次，
    # "起不来"和"起来了但用的是别的环境"在外头看不出来，有了这行一看就知道。
    log_event("解释器 %s（%s）" % (sys.version.split()[0], sys.executable))
    sys.exit(app.exec_())

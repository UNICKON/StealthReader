"""Real Qt dialogs with synthetic data; never opens or writes the user's config/books."""
import ctypes
import sys
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'libs'), str(root)]
import main as reader

app = reader.QApplication([])


def settle(seconds=.12):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        app.processEvents()
        time.sleep(.005)


class ReaderStub(reader.QWidget):
    stats_data = {}
    position = 7355
    local_start_index = 0  # The viewport has scrolled well beyond this stale buffer start.
    local_chapters = [('章节 %d' % i, i * 100, 1 if i % 5 == 0 else 2) for i in range(100)]

    def current_top_offset(self):
        return self.position

    def bookmarks_for_book(self):
        return []

    def highlights_for_book(self):
        return []


owner = ReaderStub()
title = '很长的书籍标题' * 20
stats = reader.ReadingStatsDialog(owner, book={'key':'test', 'title':title, 'pos':50, 'total':1000})
stats.tabs.setCurrentIndex(2)
stats.show()
settle()
stats.resize(1100, 760)
settle()
assert stats.width() == 1100 and stats.height() == 760
stats.resize(720, 560)
settle()
assert stats.width() == 720 and stats.height() == 560, (stats.width(), stats.height())
assert stats.session_table.viewport().height() > 50, 'long title must leave room for the session table'
assert stats.title_label.toolTip() == title
assert stats.isSizeGripEnabled()
style = ctypes.windll.user32.GetWindowLongW(ctypes.c_void_p(int(stats.winId())), -16)
assert style & 0x40000 and style & 0x10000, 'native resize frame and maximize button'
stats.close()
print('PASS: session window grows/shrinks, long titles stay bounded, resize grip and maximize are available')

marks = reader.ReadingMarksDialog(owner)
marks.show()
settle()
current = marks.toc_list.currentItem()
assert current.data(reader.Qt.UserRole) == ('jump', 7300), 'use viewport position rather than the buffer start'
assert current.font().bold()
rect = marks.toc_list.visualItemRect(current)
assert abs(rect.center().y() - marks.toc_list.viewport().rect().center().y()) <= rect.height()
owner.position = 2555
settle(.5)
assert marks.toc_list.currentItem().data(reader.Qt.UserRole) == ('jump', 2500)
assert not current.font().bold(), 'previous chapter must lose its active highlight'
marks.close()
owner.position = 6355
marks.show()
settle()
assert marks.toc_list.currentItem().data(reader.Qt.UserRole) == ('jump', 6300)
marks.tabs.setCurrentIndex(1)
marks.toc_list.scrollToTop()
marks.tabs.setCurrentIndex(0)
settle()
rect = marks.toc_list.visualItemRect(marks.toc_list.currentItem())
assert rect.top() >= 0 and rect.bottom() < marks.toc_list.viewport().height()
marks.close()
assert not marks._toc_follow_timer.isActive()
print('PASS: current chapter highlight, centering, live tracking, reopening and returning from bookmarks')

owner.local_chapters = [('前言',1000,1), ('父章节',3000,1), ('子章节',3000,2), ('下一章',4000,1)]
owner.position = 3500
marks.refresh()
assert marks.toc_list.currentRow() == 2, 'nested entries with the same offset prefer the final child'
owner.position = 500
marks.sync_current_chapter()
assert marks.toc_list.currentRow() == -1, 'text before the first chapter has no false highlight'
owner.local_chapters = []
marks.refresh()
assert marks.toc_list.count() == 1 and marks.toc_list.currentRow() == -1
marks.deleteLater()
owner.close()
settle()
print('PASS: nested chapters, front matter and books without a TOC')

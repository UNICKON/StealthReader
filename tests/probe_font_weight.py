"""字体字重：设置预览/取消、正文与字符格式一致；不启动阅读器，不改真人配置。"""
import copy
import os
import sys
from pathlib import Path
from types import SimpleNamespace, MethodType

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'libs'), str(root)]
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
import main as reader

app = reader.QApplication([])
config = copy.deepcopy(reader.DEFAULT_CONFIG)
dialog = reader.SettingsDialog(config)
dialog.weight_combo.setCurrentIndex(dialog.weight_combo.findData(reader.QFont.DemiBold))
assert config['font_weight'] == reader.QFont.DemiBold
dialog.reject()
assert config['font_weight'] == reader.QFont.Normal, 'cancel must restore previewed weight'

view = reader.ReaderTextEdit()
view.setPlainText('文字发虚时调整字重，翻页后也应保持。')
target = SimpleNamespace(config=config, text_edit=view)
for name in ('book_font_px', '_book_font', '_pt_for_px'):
    setattr(target, name, MethodType(getattr(reader.StealthReader, name), target))
for weight in (reader.QFont.Normal, reader.QFont.Medium, reader.QFont.DemiBold, reader.QFont.Bold):
    config['font_weight'] = weight
    reader.StealthReader._pin_book_font(target)
    assert view.font().weight() == weight
    assert view.document().defaultFont().weight() == weight
    assert view.document().begin().begin().fragment().charFormat().fontWeight() == weight
print('Font weight: preview, cancellation, control, document and character formats passed')

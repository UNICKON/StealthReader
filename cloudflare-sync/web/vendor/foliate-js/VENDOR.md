# foliate-js（保留 StealthReader 本地补丁）

- 上游：https://github.com/johnfactotum/foliate-js
- commit：78914aef4466eb960965702401634c2cb348e9b1（2026-05-01）
- 许可证：MIT（见同目录 LICENSE）；vendor/zip.js 是 BSD-3-Clause，vendor/fflate.js 是 MIT
- 只拷了用得到的模块：view/epub/epubcfi/paginator/fixed-layout/overlayer/progress/text-walker/comic-book/mobi/fb2/search
- 本地补丁位于 `paginator.js`：手机点击/滑动识别、滚动位置保持、隐藏滚动条、相邻章节连续滚动与按视口范围缓存（短章自动补齐）、预载及销毁清理。
- 升级时先移植上述补丁，再运行 `tests/probe_reader_ui.py`、`tests/probe_web_mobile.py`、`tests/probe_reader_interactions.py`。直接覆盖会丢失手机阅读交互。

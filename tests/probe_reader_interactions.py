"""Synthetic EPUB + real mobile browser: continuous chapters, panels and current TOC."""
import hashlib
import io
import json
import socket
import time
import zipfile

import mini_cdp
import reader_mock_server as mock
from probe_web_mobile import HOOK, tap


def make_book(paragraphs=14):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        items = '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        items += ''.join('<item id="c%d" href="c%d.xhtml" media-type="application/xhtml+xml"/>' % (i, i) for i in range(40))
        spine = ''.join('<itemref idref="c%d"/>' % i for i in range(40))
        z.writestr('book.opf', '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">test-interactions</dc:identifier><dc:title>交互测试</dc:title><dc:language>zh-CN</dc:language></metadata><manifest>%s</manifest><spine>%s</spine></package>' % (items, spine))
        links = ''.join('<li><a href="c%d.xhtml">章节 %d</a></li>' % (i, i) for i in range(40))
        z.writestr('nav.xhtml', '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>目录</title></head><body><nav epub:type="toc"><ol>%s</ol></nav></body></html>' % links)
        for i in range(40):
            body = '<h1>章节 %d</h1>' % i + ''.join('<p>第%d段，%s</p>' % (n, '连续阅读正文清晰，章节之间自然衔接。' * 4) for n in range(paragraphs))
            z.writestr('c%d.xhtml' % i, '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>章节 %d</title></head><body>%s</body></html>' % (i, body))
    data = out.getvalue()
    sha = hashlib.sha256(data).hexdigest()
    mock.BOOK.update(sha=sha, uid=sha[:16], name='交互测试.epub', bytes=data, total=10000)
    mock.BLOBS[sha] = {'bytes': data, 'name': '交互测试.epub'}


SNAPSHOT = """JSON.stringify((() => {
 const r=document.querySelector('#view').renderer;
 const root=window.__shadows.find(s=>s.host===r), box=root.querySelector('#container');
 return {index:r.getContents()[0]?.index,start:r.start,size:r.size,viewSize:r.viewSize,
   top:box.scrollTop, scrollHeight:box.scrollHeight,
   frames:r.getContents().map(c=>({i:c.index,rect:c.doc.defaultView.frameElement.getBoundingClientRect().top,h:c.doc.defaultView.frameElement.getBoundingClientRect().height})),
   errors:window.__errs.length};
})())"""


def main():
    make_book()
    srv, port = mock.start(0)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        debug_port = sock.getsockname()[1]
    proc, cdp = mini_cdp.launch(port=debug_port)
    try:
        cdp.call('Page.enable'); cdp.call('Runtime.enable')
        cdp.call('Emulation.setDeviceMetricsOverride', {'width':390, 'height':844, 'deviceScaleFactor':3, 'mobile':True})
        cdp.call('Emulation.setTouchEmulationEnabled', {'enabled':True, 'maxTouchPoints':5})
        cdp.call('Page.addScriptToEvaluateOnNewDocument', {'source': HOOK + "localStorage.setItem('sr.layout.v1',JSON.stringify({flow:'scrolled',cols:1}));"})
        cdp.call('Page.navigate', {'url':'http://127.0.0.1:%d/r/' % port})
        cdp.wait_js("!document.querySelector('#login').hidden", 20)
        time.sleep(.3)
        cdp.js("document.querySelector('#token').value='demo-token';document.querySelector('#login-form').requestSubmit();1")
        cdp.wait_js("document.querySelectorAll('.book').length>0", 20)
        cdp.js("document.querySelector('.book').click();1")
        cdp.wait_js("document.querySelector('#view').renderer?.getContents().length>=2", 20)
        time.sleep(1)
        initial = json.loads(cdp.js(SNAPSHOT))
        assert initial['index'] == 0 and len(initial['frames']) == 2
        cdp.js("""(async()=>{
          const r=document.querySelector('#view').renderer;
          const styles=r.getContents()[0].doc.head.querySelector('style:last-of-type').textContent;
          await r.goTo({index:1,anchor:0});
          r.setStyles(styles); // Fonts/resize can settle before the queued scroll event.
        })()""", await_promise=True)
        time.sleep(.3)
        entered = json.loads(cdp.js(SNAPSHOT))
        assert entered['index']==1 and entered['start']<2, 'entering a cached chapter must not double its offset and jump to its end'
        cdp.js("document.querySelector('#view').renderer.goTo({index:0,anchor:0})", await_promise=True)
        time.sleep(.2)
        cdp.js("{const r=document.querySelector('#view').renderer;r.scrollToAnchor((r.viewSize-r.size*.5)/r.viewSize)};1")
        time.sleep(.4)
        boundary = json.loads(cdp.js(SNAPSHOT))
        first, second = sorted(boundary['frames'], key=lambda f:f['i'])
        assert first['rect'] < 0 < second['rect'] < 844, 'both chapters must be visible at the boundary'
        assert abs(second['rect'] - first['rect'] - first['h']) < 2, 'no extra gap between chapters'
        print('PASS: two chapters share a seamless viewport; scrollbars are hidden', flush=True)
        assert cdp.js("getComputedStyle(window.__shadows.find(s=>s.host===document.querySelector('#view').renderer).querySelector('#container')).scrollbarWidth") == 'none'
        for n in range(8):
            cdp.js("document.querySelector('#view').renderer.scrollContinuous(500);1")
            time.sleep(.15)
        time.sleep(.4)
        after = json.loads(cdp.js(SNAPSHOT))
        assert after['index'] >= 1 and len(after['frames']) <= 3
        assert after['index'] - 1 in [f['i'] for f in after['frames']], 'previous chapter stays available'
        cdp.js("""{
          const r=document.querySelector('#view').renderer;
          const box=window.__shadows.find(s=>s.host===r).querySelector('#container');
          const contents=r.getContents(), active=contents[0].doc;
          const below=contents.find(c=>c.index>contents[0].index).doc;
          box.scrollTop+=90; // A new gesture before its asynchronous scroll event arrives.
          below.body.style.setProperty('padding-bottom','37px','important');
          r.setStyles(active.head.querySelector('style:last-of-type').textContent);
        };1""")
        time.sleep(.3)
        resized = json.loads(cdp.js(SNAPSHOT))
        assert resized['index'] == after['index'] and abs(resized['start']-after['start']-90)<2, 'chapter resize must not rewind a pending scroll gesture'
        after = resized
        print('PASS: resizing a prefetched chapter cannot rewind a new scroll gesture', flush=True)
        cdp.js("document.body.classList.add('bare');1")
        tap(cdp,195,420)
        time.sleep(.3)
        tapped = json.loads(cdp.js(SNAPSHOT))
        assert not cdp.js("document.body.classList.contains('bare')"), 'tapping a prefetched chapter opens the HUD'
        assert abs(tapped['top']-after['top']) <= 1 and tapped['index']==after['index'], 'tap must not move the book'
        print('PASS: bounded chapter cache, reading position and taps after crossing chapters', flush=True)

        cdp.js("document.querySelector('#open-tools').click();1")
        assert cdp.js("!document.querySelector('#panel-backdrop').hidden")
        pos = cdp.js("document.querySelector('#pos').textContent")
        tap(cdp,30,100)
        time.sleep(.2)
        assert cdp.js("document.querySelector('#tools').hidden && document.querySelector('#panel-backdrop').hidden")
        assert cdp.js("document.querySelector('#pos').textContent") == pos
        cdp.js("document.querySelector('#open-tools').click();document.querySelector('#toc').click();1")
        assert cdp.js("document.querySelector('#tools').hidden && !document.querySelector('#toc-panel').hidden")
        cdp.js("document.querySelector('#toc-list [data-href=\"c24.xhtml\"]').click();1")
        cdp.wait_js("document.querySelector('#view').lastLocation?.tocItem?.href==='c24.xhtml'", 20)
        cdp.js("document.querySelector('#toc').click();1")
        assert cdp.js("document.querySelector('#toc-list [aria-current=location]').dataset.href") == 'c24.xhtml'
        assert cdp.js("(()=>{const a=document.querySelector('#toc-list [aria-current=location]').getBoundingClientRect(),b=document.querySelector('#toc-list').getBoundingClientRect();return a.top>=b.top&&a.bottom<=b.bottom})()")
        cdp.js("document.querySelector('#toc').focus();1")
        cdp.call('Input.dispatchKeyEvent', {'type':'keyDown','key':'Escape','windowsVirtualKeyCode':27})
        assert cdp.js("document.querySelector('#toc-panel').hidden && document.querySelector('#panel-backdrop').hidden")
        cdp.js("document.querySelector('#toc').click();document.querySelector('#toc-list [aria-current=location]').focus();1")
        cdp.call('Input.dispatchKeyEvent', {'type':'keyDown','key':' ','windowsVirtualKeyCode':32})
        time.sleep(.3)
        assert cdp.js("document.querySelector('#toc-panel').hidden")
        assert cdp.js("document.querySelector('#view').renderer.start") == 0, 'Space selects a TOC entry without also paging the book'
        print('PASS: outside tap dismisses without navigation; panels are exclusive; TOC centers current chapter; Escape closes', flush=True)

        cdp.js("document.querySelector('#open-tools').click();document.querySelector('[data-act=flow-page]').click();document.querySelector('#panel-backdrop').click();1")
        cdp.wait_js("document.querySelector('#view').renderer.getContents().length===1", 20)
        assert cdp.js("document.querySelector('#view').renderer.getContents()[0].index") == 24
        cdp.js("document.querySelector('#open-tools').click();document.querySelector('[data-act=flow-scroll]').click();document.querySelector('#panel-backdrop').click();1")
        cdp.wait_js("document.querySelector('#view').renderer.getContents().length===3", 20)
        assert cdp.js("document.querySelector('#view').renderer.getContents()[0].index") == 24
        time.sleep(.4)
        errors = json.loads(cdp.js('JSON.stringify(window.__errs)'))
        assert not errors, errors[:4]
        print('PASS: changing layouts preserves chapter, releases old frames and produces no browser errors', flush=True)
    finally:
        proc.kill()
        srv.shutdown()


if __name__ == '__main__':
    main()

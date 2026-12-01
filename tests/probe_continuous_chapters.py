"""Regression: short EPUB sections must fill the viewport and scroll without jumps."""
import json
import socket
import time

import mini_cdp
import reader_mock_server as mock
from probe_reader_interactions import make_book, SNAPSHOT
from probe_web_mobile import HOOK, IPHONE_UA, swipe


def main():
    make_book(paragraphs=1)  # About 245px per chapter, compared to an 822px viewport.
    srv, port = mock.start(0)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        debug_port = sock.getsockname()[1]
    proc, cdp = mini_cdp.launch(port=debug_port)
    try:
        cdp.call('Page.enable'); cdp.call('Runtime.enable')
        cdp.call('Emulation.setUserAgentOverride', {'userAgent': IPHONE_UA})
        cdp.call('Emulation.setDeviceMetricsOverride', {'width':390, 'height':844, 'deviceScaleFactor':3, 'mobile':True})
        cdp.call('Emulation.setTouchEmulationEnabled', {'enabled':True, 'maxTouchPoints':5})
        cdp.call('Page.addScriptToEvaluateOnNewDocument', {'source':HOOK + "localStorage.setItem('sr.layout.v1',JSON.stringify({flow:'scrolled',cols:1}));"})
        cdp.call('Page.navigate', {'url':'http://127.0.0.1:%d/r/' % port})
        cdp.wait_js("!document.querySelector('#login').hidden", 20)
        time.sleep(.2)
        cdp.js("document.querySelector('#token').value='demo-token';document.querySelector('#login-form').requestSubmit();1")
        cdp.wait_js("document.querySelectorAll('.book').length>0", 20)
        cdp.js("document.querySelector('.book').click();1")
        cdp.wait_js("(()=>{const r=document.querySelector('#view').renderer;return r?.continuous && r.getContents().reduce((n,c)=>n+c.doc.defaultView.frameElement.getBoundingClientRect().height,0)>=r.size*2})()", 20)

        def snapshot():
            return json.loads(cdp.js(SNAPSHOT))

        def position(state):
            return state['index'] * state['viewSize'] + state['start']

        first = snapshot()
        assert first['scrollHeight'] > first['size'], 'short chapters must not leave an unscrollable blank screen'
        assert max(f['rect']+f['h'] for f in first['frames']) >= 844
        print('PASS: short chapters fill the viewport and preload beyond its edge', flush=True)

        previous = first
        for direction in [1] * 16 + [-1] * 8:
            moved = cdp.js('document.querySelector("#view").renderer.scrollContinuous(%d)' % (direction * 245))
            assert moved, 'removing offscreen chapters must not turn a real scroll into a false edge event'
            time.sleep(.1)
            current = snapshot()
            assert abs(position(current)-position(previous)-direction*245) < 3, (previous, current)
            assert len(current['frames']) <= 14, 'retain a viewport-sized window rather than the whole book'
            frames = sorted(current['frames'], key=lambda f:f['i'])
            assert all(b['i']==a['i']+1 and abs(a['rect']+a['h']-b['rect'])<2 for a,b in zip(frames,frames[1:]))
            previous = current
        print('PASS: forward/backward scrolling and cache eviction preserve the exact reading position', flush=True)

        before = position(snapshot())
        swipe(cdp, 195, 650, 195, 250, steps=10, dwell=.035)
        time.sleep(1)
        assert position(snapshot()) > before
        time.sleep(.3)
        state = snapshot()
        assert cdp.js("document.querySelector('#view').lastLocation.section.current") == state['index']
        print('PASS: real touch crosses short chapters and keeps chapter progress aligned', flush=True)

        cdp.js('document.querySelector("#view").renderer.goTo({index:39});1')
        cdp.wait_js('document.querySelector("#view").renderer.getContents().some(c=>c.index===39)',20)
        time.sleep(.4)
        cdp.js('document.querySelector("#view").renderer.scrollContinuous(100000);1')
        time.sleep(.4)
        end = snapshot()
        assert any(f['i']==39 and f['rect']<844 and f['rect']+f['h']>0 for f in end['frames'])
        for _ in range(3):
            cdp.js('document.querySelector("#view").renderer.next();1')
            time.sleep(.15)
        assert abs(position(snapshot())-position(end)) < 2, 'extra gestures at book end must not change the chapter behind a stationary viewport'
        errors = json.loads(cdp.js('JSON.stringify(window.__errs)'))
        assert not errors, errors[:4]
        print('PASS: final short chapter stays visible; repeated next at book end does not jump or misreport progress', flush=True)
    finally:
        proc.kill()
        srv.shutdown()


if __name__ == '__main__':
    main()

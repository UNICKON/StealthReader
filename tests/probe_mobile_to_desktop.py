"""Browser back-to-shelf -> HTTP sync -> desktop apply/save, using synthetic books only."""
import copy
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace, MethodType

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'libs'), str(root)]
import main as reader
import sync_engine as sync
import mini_cdp
import reader_mock_server as mock
from probe_reader_interactions import make_book
from probe_web_mobile import HOOK


def main():
    make_book()
    start = time.time() - 3600
    session = {'k':mock.BOOK['uid'],'title':'手机会话','start':start,'end':start+120,'sec':120,'chars':600,'gaps':[]}
    mock.FAIL_STATS_PUT = True
    srv, port = mock.start(0)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); debug_port = sock.getsockname()[1]
    proc, cdp = mini_cdp.launch(port=debug_port)
    old_config, old_stats = reader.CONFIG_FILE, reader.stats_path
    try:
        cdp.call('Page.enable'); cdp.call('Runtime.enable')
        cdp.call('Page.addScriptToEvaluateOnNewDocument', {'source':HOOK+
            "if(window.top===window){localStorage.setItem('sr.pendingstats.v1',"+json.dumps(json.dumps([session]))+");"+
            "localStorage.setItem('sr.layout.v1',JSON.stringify({flow:'scrolled',cols:1}));}"})
        base = 'http://127.0.0.1:%d' % port
        cdp.call('Page.navigate', {'url':base+'/r/'})
        cdp.wait_js("!document.querySelector('#login').hidden",20); time.sleep(.2)
        cdp.js("document.querySelector('#token').value='demo-token';document.querySelector('#login-form').requestSubmit();1")
        cdp.wait_js("document.querySelectorAll('.book').length>0",20)
        cdp.js("document.querySelector('.book').click();1")
        cdp.wait_js("document.querySelector('#view').renderer?.getContents().length>=2",20)
        cdp.wait_js("/\\d+%/.test(document.querySelector('#pos').textContent)",20)
        mock.FAIL_STATS_PUT = False
        # Leave before the normal 250ms relocate debounce. Back must sample this position.
        cdp.js("document.querySelector('#view').renderer.scrollContinuous(1000);document.querySelector('#back').click();1")
        cdp.wait_js("document.querySelector('#shelf-sync').textContent.includes('已同步到云端')",20)
        progress = mock.STATE['progress']['books'][mock.BOOK['uid']]
        assert progress['pos'] > 0
        assert len(mock.STATE['stats']['sessions']) == 1
        assert not cdp.js("localStorage.getItem('sr.pendingstats.v1')")
        print('PASS: back samples the latest viewport and uploads both progress and queued statistics',flush=True)

        with tempfile.TemporaryDirectory(prefix='sr-phone-desktop-') as folder:
            book = Path(folder)/'book.epub'; book.write_bytes(mock.BOOK['bytes'])
            key = os.path.normcase(os.path.abspath(book))
            reader.CONFIG_FILE = str(Path(folder)/'config.json')
            reader.stats_path = lambda: str(Path(folder)/'stats.json')
            config = {'last_local_pos':100, 'local_book_positions':{key:100},
                      'local_book_totals':{key:10000}, 'local_book_times':{key:1}, 'local_book_hidden':[]}
            desktop = SimpleNamespace(config=config, is_local_mode=True, local_file_path=str(book),
                local_full_text='正文'*20000, local_start_index=100, visible_pos=100,
                stats_data={'sessions':[],'days':{},'books':{}}, stats_session={'pos':100},
                annotations={}, _sync_applying=False, shelf_dialog=None, stats_dialog=None,
                width=lambda:900,height=lambda:660, sync_kick=lambda *a,**k:None,
                _book_veiled=lambda:False, persist_annotations=lambda:None,
                _stats_flush=lambda reason:None,
                sync_status_signal=SimpleNamespace(emit=lambda info:None))
            desktop.current_top_offset = lambda: desktop.visible_pos
            desktop.repage_to = lambda pos: setattr(desktop,'visible_pos',pos)
            for name in ('book_pos_key','note_book_read','note_book_opened','_stash_book_pos','save_config','_stats_commit','_panel_alive','_on_sync_applied'):
                setattr(desktop,name,MethodType(getattr(reader.StealthReader,name),desktop))
            desktop.note_book_opened(str(book), 10000)
            desktop.save_config()
            assert desktop.config['local_book_times'][key] == 1, 'restoring the old book at startup must not defeat newer phone progress'
            worker = sync.SyncWorker(base_url=base, token='demo-token', device_name='desktop-test',
                state_path=str(Path(folder)/'sync.json'),apply_cb=desktop._on_sync_applied,
                log=lambda message:None,books=False,cookies=False)
            worker._round({'config':copy.deepcopy(config),'stats':copy.deepcopy(desktop.stats_data),'annotations':{}},'test')
            assert desktop.visible_pos == progress['pos'], (desktop.visible_pos, progress['pos'])
            assert desktop.config['local_book_positions'][key] == progress['pos']
            persisted = json.loads(Path(reader.CONFIG_FILE).read_text())
            assert persisted['local_book_positions'][key] == progress['pos'], 'saving must not restore stale desktop progress'
            assert any(s['k']==key and s['sec']==120 for s in desktop.stats_data['sessions'])
            remote_time = desktop.config['local_book_times'][key]
            desktop.save_config()
            assert desktop.config['local_book_times'][key] == remote_time, 'idle saves must not stamp old progress as new reading'
            assert desktop.stats_session['pos'] == progress['pos'], 'received progress is not counted as desktop reading'
            desktop.config['last_local_pos'] = desktop.visible_pos = progress['pos'] + 200
            desktop.config['local_book_times'][key] = remote_time + 10
            desktop._on_sync_applied({'kinds':{'progress':{'_schema_ok':True,
                'local_book_positions':{key:progress['pos']},'local_book_times':{key:remote_time}}}})
            assert desktop.config['local_book_positions'][key] == progress['pos'] + 200, 'late background result cannot overwrite newer desktop reading'
            print('PASS: desktop HTTP merge, current book, persisted progress and reading sessions match the phone',flush=True)
    finally:
        reader.CONFIG_FILE, reader.stats_path = old_config, old_stats
        proc.kill(); srv.shutdown()


if __name__ == '__main__':
    main()

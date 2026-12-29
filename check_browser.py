import hashlib
import io
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
with tempfile.TemporaryDirectory(dir=ROOT) as directory, sync_playwright() as pw:
    base = Path(directory)
    process = subprocess.Popen([str(ROOT / '.venv/Scripts/python.exe'), '-c',
        "import sys; from album import *; from waitress import create_server; "
        "server=create_server(create_app(Path(sys.argv[1])), host='127.0.0.1', port=0, max_request_body_size=CHUNK+1); "
        "print(server.effective_port,flush=True);server.run()", directory], stdout=subprocess.PIPE, text=True)
    try:
        url = 'http://127.0.0.1:' + process.stdout.readline().strip()
        browser = pw.chromium.launch(channel='msedge')
        errors = []
        def visitor(role='access'):
            page = browser.new_page(viewport={'width': 375, 'height': 812}, is_mobile=True, has_touch=True)
            page.set_default_timeout(10000)
            page.add_init_script('''
              Object.defineProperty(navigator, 'canShare', {value: data => data.files.length > 0});
              Object.defineProperty(navigator, 'share', {value: async ({files}) => {
                window.shared = await Promise.all(files.map(async file => {
                  const hash = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
                  return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, '0')).join('');
                }));
              }});
            ''')
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(url)
            page.fill('#code', (base / f'{role}.txt').read_text())
            page.click('#enter')
            page.wait_for_selector('#home')
            return page
        sender = visitor()
        assert sender.is_visible('#emptyUpload')
        for width in (320, 375, 430, 768, 1024, 1440):
            sender.set_viewport_size({'width':width, 'height':812})
            assert sender.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
            assert sender.locator('#add').evaluate('button => button.getBoundingClientRect().right <= innerWidth')
        sender.set_viewport_size({'width':375,'height':812})
        files = [base / '蓝.png', base / '黄.jpg']
        Image.new('RGB', (1800, 1800), 'blue').save(files[0], compress_level=0)
        Image.new('RGB', (640, 480), 'yellow').save(files[1])
        offsets = []
        def interrupt(route):
            query = parse_qs(urlparse(route.request.url).query)
            if query['name'][0] == files[0].name:
                offsets.append(int(query['offset'][0]))
                if offsets[-1] and len(offsets) <= 4:
                    route.abort()
                    return
            route.continue_()
        sender.route('**/upload/**', interrupt)
        sender.set_input_files('#picker', files)
        sender.click('#retry')
        sender.wait_for_selector('.tile:nth-child(2)')
        assert offsets == [0, *([8 * 1024**2] * 4)], offsets
        sender.unroute('**/upload/**')
        friend = visitor()
        assert friend.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert friend.is_hidden('#create')
        requests = []
        friend.on('request', lambda request: requests.append(urlparse(request.url).path))
        friend.get_by_alt_text('黄.jpg').click()
        friend.wait_for_selector('#media img[src^="/thumb/"]')
        assert not any(path.startswith('/file/') for path in requests)
        with friend.expect_download() as event:
            friend.click('#save')
        assert event.value.path().read_bytes() == files[1].read_bytes()
        touch = friend.context.new_cdp_session(friend)
        touch.send('Input.dispatchTouchEvent', {'type':'touchStart', 'touchPoints':[{'x':285, 'y':260}]})
        touch.send('Input.dispatchTouchEvent', {'type':'touchMove', 'touchPoints':[{'x':45, 'y':268}]})
        touch.send('Input.dispatchTouchEvent', {'type':'touchEnd', 'touchPoints':[]})
        assert '蓝.png' in friend.inner_text('#name')
        friend.click('#close')
        tile = friend.locator('.tile').first.bounding_box()
        touch.send('Input.dispatchTouchEvent', {'type':'touchStart','touchPoints':[{'x':tile['x']+30,'y':tile['y']+30}]})
        friend.wait_for_selector('.tile[aria-pressed=true]')
        touch.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})
        assert friend.locator('.tile[aria-pressed=true]').count() == 1
        friend.click('#choose')
        friend.click('#choose')
        for button in friend.locator('.tile').all():
            button.click()
        friend.click('#savePhone')
        friend.click('#shareFiles')
        friend.wait_for_selector('#saveDialog', state='hidden')
        assert sorted(friend.evaluate('window.shared')) == sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in files)
        with friend.expect_download() as event:
            friend.click('#download')
        with zipfile.ZipFile(event.value.path()) as archive:
            assert sorted(archive.read(n) for n in archive.namelist()) == sorted(p.read_bytes() for p in files)
        owner = visitor('admin')
        owner.once('dialog', lambda dialog: dialog.accept('海边'))
        owner.click('#create')
        owner.wait_for_selector('#remove')
        owner.select_option('#album', '-1')
        owner.click('#choose')
        owner.get_by_alt_text('黄.jpg').click()
        owner.select_option('#move', label='海边')
        owner.wait_for_selector('#selection', state='hidden')
        owner.select_option('#album', label='海边')
        assert owner.locator('.tile').count() == 1
        with owner.expect_download() as event:
            owner.click('#export')
        with zipfile.ZipFile(event.value.path()) as archive:
            assert len(archive.namelist()) == 1
            assert archive.read(archive.namelist()[0]) == files[1].read_bytes()
        for folder in ['海边', '回收站']:
            owner.select_option('#album', label=folder)
            owner.click('#choose')
            owner.get_by_alt_text('黄.jpg').click()
            owner.once('dialog', lambda dialog: dialog.accept())
            owner.click('#trash')
            owner.wait_for_selector('#selection', state='hidden')
            assert owner.locator('.tile').count() == 0
        owner.select_option('#album', label='海边')
        owner.once('dialog', lambda dialog: dialog.accept())
        owner.click('#remove')
        owner.wait_for_selector('#remove', state='hidden')
        assert owner.locator('.tile').count() == 2
        movie = base / 'clip.mp4'
        ffmpeg = next((ROOT / '.venv/Lib/site-packages/imageio_ffmpeg/binaries').glob('*.exe'))
        subprocess.run([str(ffmpeg), '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=64x64:d=2', str(movie)], check=True)
        xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               '<rdf:Description xmlns:GCamera="http://ns.google.com/photos/1.0/camera/" GCamera:MicroVideo="1" '
               f'GCamera:MicroVideoOffset="{movie.stat().st_size}"/></rdf:RDF></x:xmpmeta>')
        motion = base / 'motion.jpg'
        Image.new('RGB', (80, 64), 'green').save(motion, xmp=xmp.encode())
        with motion.open('ab') as stream:
            stream.write(movie.read_bytes())
        sender.set_input_files('#picker', motion)
        sender.click('[data-kind=live]')
        sender.click('.tile.live')
        sender.click('#playLive')
        assert sender.locator('video').evaluate('''video => new Promise(resolve => {
            if (video.currentTime > 0) resolve(true);
            video.addEventListener('timeupdate', () => resolve(video.currentTime > 0), {once: true});
            setTimeout(() => resolve(false), 5000);
        })''')
        with sender.expect_download() as event:
            sender.click('#save')
        assert event.value.path().read_bytes() == motion.read_bytes()
        desktop = browser.new_page(viewport={'width': 1440, 'height': 900})
        desktop.set_default_timeout(10000)
        desktop.on('pageerror', lambda error: errors.append(str(error)))
        desktop.goto(url)
        desktop.fill('#code', (base / 'access.txt').read_text())
        desktop.click('#enter')
        desktop.wait_for_selector('.tile.live')
        desktop.click('nav button[data-album="-2"]')
        assert desktop.inner_text('#title') == '回收站'
        desktop.click('nav button[data-album="-1"]')
        desktop.fill('#search', '黄.jpg')
        assert desktop.locator('.tile').count() == 1
        desktop.fill('#search', '')
        desktop.click('#sort')
        assert desktop.locator('.tile').last.evaluate("el => el.classList.contains('live')")
        desktop.click('#sort')
        desktop.locator('.tile').first.click(modifiers=['Control'])
        desktop.locator('.tile').last.click(modifiers=['Shift'])
        assert desktop.locator('.tile[aria-pressed=true]').count() == 3
        desktop.click('#clear')
        desktop.keyboard.press('Control+a')
        assert desktop.locator('.tile[aria-pressed=true]').count() == 3
        desktop.keyboard.press('Escape')
        desktop.click('[data-kind=photo]')
        desktop.click('#choose')
        desktop.click('#all')
        with desktop.expect_download() as event:
            desktop.click('#download')
        with zipfile.ZipFile(event.value.path()) as archive:
            assert sorted(archive.read(n) for n in archive.namelist()) == sorted(p.read_bytes() for p in files)
        desktop.evaluate('''() => {
          items = Array.from({length:101}, (_,i) => ({...visible[0], id:i.toString(16).padStart(64,'0')}));
          selected.clear(); render();
        }''')
        desktop.click('#all')
        desktop.click('#download')
        assert desktop.locator('#parts a').count() == 2
        friend.click('#refresh')
        friend.wait_for_selector('.tile.live')
        friend.click('#choose')
        friend.click('#all')
        friend.once('dialog', lambda dialog: dialog.accept())
        friend.click('#trash')
        friend.wait_for_selector('#selection', state='hidden')
        friend.select_option('#album', label='回收站')
        assert friend.locator('.tile').count() == 3
        friend.click('#choose')
        friend.locator('.tile.live').click()
        friend.once('dialog', lambda dialog: dialog.accept())
        friend.click('#purge')
        friend.wait_for_selector('#selection', state='hidden')
        assert friend.locator('.tile').count() == 2
        friend.once('dialog', lambda dialog: dialog.dismiss())
        friend.click('#emptyTrash')
        assert friend.locator('.tile').count() == 2
        friend.once('dialog', lambda dialog: dialog.accept('清空'))
        friend.click('#emptyTrash')
        friend.wait_for_selector('.empty')
        assert not list((base / 'originals').iterdir())
        assert not list((base / 'previews').iterdir())
        sender.reload()
        sender.wait_for_selector('#emptyUpload')
        sender.evaluate('''() => {
            const send = XMLHttpRequest.prototype.send;
            window.peak = 0;
            let active = 0;
            XMLHttpRequest.prototype.send = function(body) {
                window.peak = Math.max(window.peak, ++active);
                this.addEventListener('loadend', () => active--, {once:true});
                return send.call(this, body);
            };
        }''')
        batch = []
        for n in range(24):
            image = base / f'parallel-{n}.jpg'
            Image.new('RGB', (256, 256), (n * 10, 40, 90)).save(image)
            batch.append(image)
        sender.set_input_files('#picker', batch)
        sender.wait_for_selector('.tile:nth-child(24)', timeout=30000)
        peak = sender.evaluate('window.peak')
        print('Peak concurrent upload requests:', peak)
        assert peak == 20, peak
        assert {file.name for file in (base / 'originals').iterdir()} == {hashlib.sha256(file.read_bytes()).hexdigest() for file in batch}
        sender.click('#uploadHint summary')
        sender.select_option('#parallelism', '32')
        sender.reload()
        sender.wait_for_selector('#home')
        assert sender.input_value('#parallelism') == '32'
        friend.click('#exit')
        friend.wait_for_selector('#gate')
        assert not errors, errors
        print('Edge mobile + desktop: upload, save handoff, albums, trash, ZIP, live, shortcuts, batches OK')
    finally:
        process.terminate()
        process.wait()

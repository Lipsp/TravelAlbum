import msvcrt
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
URL = re.compile(r'https://[a-z0-9-]+\.trycloudflare\.com\b')


def supervise(root, launch, alive, interval=1):
    status = root / 'share.txt'
    stop = root / 'stop.flag'
    log = root / 'tunnel.log'
    while alive() and not stop.exists():
        status.write_text('正在连接公网，请稍后重新打开此文件。', encoding='utf-8')
        with log.open('wb') as output:
            child = launch(output)
        try:
            address = None
            connected = False
            started = time.monotonic()
            with log.open(encoding='utf-8', errors='replace') as stream:
                while alive() and not stop.exists() and child.poll() is None:
                    if not connected:
                        text = stream.read()
                        address = address or URL.search(text)
                        if address and 'Registered tunnel connection' in text:
                            status.write_text(address.group() + '\n', encoding='utf-8')
                            connected = True
                        elif time.monotonic() - started > 90:
                            break
                    time.sleep(interval)
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait()
        if not alive() or stop.exists():
            break
        status.write_text('隧道断开，正在重试。详见 data/tunnel.log。', encoding='utf-8')
        for _ in range(10):
            if stop.exists() or not alive():
                break
            time.sleep(interval)
    status.write_text('已停止分享。', encoding='utf-8')


def run():
    from album import CHUNK, create_app, create_server

    app = create_app(DATA)
    app.config['SESSION_COOKIE_SECURE'] = True
    tempfile.tempdir = str(DATA / 'incoming')
    server = create_server(app, host='127.0.0.1', port=8765, threads=8, max_request_body_size=CHUNK + 1)
    worker = Thread(target=server.run, daemon=True)
    worker.start()

    def launch(log):
        return subprocess.Popen([str(ROOT / 'tools/cloudflared.exe'), 'tunnel', '--no-autoupdate',
                                 '--url', 'http://127.0.0.1:8765'], cwd=ROOT, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)

    supervise(DATA, launch, worker.is_alive)
    if not worker.is_alive():
        raise RuntimeError('Local server stopped unexpectedly')
    server.close()
    server.task_dispatcher.shutdown(timeout=10)


if __name__ == '__main__':
    DATA.mkdir(exist_ok=True)
    with (DATA / 'background.lock').open('a+b') as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            sys.exit(0)
        (DATA / 'stop.flag').unlink(missing_ok=True)
        with (DATA / 'background.log').open('w', encoding='utf-8', buffering=1) as log:
            sys.stdout = sys.stderr = log
            try:
                run()
            except Exception:
                traceback.print_exc()
                (DATA / 'share.txt').write_text('后台启动或运行失败，请查看 data/background.log。', encoding='utf-8')
                sys.exit(1)

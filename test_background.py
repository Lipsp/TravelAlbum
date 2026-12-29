import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Thread

from background import supervise


class BackgroundTest(unittest.TestCase):
    def test_retry_publish_and_stop(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            root = Path(folder)
            status = root / 'share.txt'
            children = []

            def launch(log):
                code = 'raise SystemExit(1)' if not children else (
                    "import time;print('https://sample.trycloudflare.com',flush=True);"
                    "print('Registered tunnel connection',flush=True);time.sleep(30)")
                child = subprocess.Popen([sys.executable, '-c', code], stdout=log, stderr=log)
                children.append(child)
                return child

            worker = Thread(target=supervise, args=(root, launch, lambda: True, .05), daemon=True)
            worker.start()
            try:
                for _ in range(100):
                    if status.exists() and 'https://sample.trycloudflare.com' in status.read_text(encoding='utf-8'):
                        break
                    time.sleep(.05)
                else:
                    self.fail('No connected URL')
                self.assertEqual(len(children), 2)
            finally:
                (root / 'stop.flag').touch()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertIsNotNone(children[-1].poll())
            self.assertNotIn('https://', status.read_text(encoding='utf-8'))

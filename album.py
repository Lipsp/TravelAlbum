import argparse
import gzip
import hashlib
import io
import os
import tempfile
import webbrowser
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
from collections import deque
from contextlib import closing
from datetime import datetime
from pathlib import Path
from functools import lru_cache
from threading import BoundedSemaphore, Lock

import imageio_ffmpeg
import zipstream
from flask import Flask, Response, abort, request, send_file, session
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from motion import extract_clip, identifier, metadata, pairs
from waitress import create_server
from werkzeug.exceptions import HTTPException

register_heif_opener()
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
ROOT = Path(__file__).resolve().parent
CHUNK = 8 * 1024**2
LIMIT = 8 * 1024**3
IMAGES = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.heic': 'HEIF', '.heif': 'HEIF', '.png': 'PNG', '.webp': 'WEBP'}
VIDEOS = {'.mp4', '.mov', '.m4v'}


def preview(source, thumb, ext):
    try:
        if ext in VIDEOS:
            subprocess.run([FFMPEG, '-nostdin', '-loglevel', 'error', '-y', '-protocol_whitelist', 'file',
                            '-f', 'mov', '-i', str(source), '-map', '0:v:0', '-frames:v', '1',
                            '-vf', 'scale=640:640:force_original_aspect_ratio=decrease', str(thumb)],
                           timeout=40, check=True, stderr=subprocess.DEVNULL)
            if not thumb.exists() or not thumb.stat().st_size:
                raise ValueError()
            return True
        with Image.open(source, formats=[IMAGES[ext]]) as image:
            if image.width * image.height > 80000000:
                abort(400, '照片超过 8000 万像素')
            image.thumbnail((1280, 1280))
            ImageOps.exif_transpose(image).convert('RGB').save(thumb, quality=84)
            return ext != '.png' or any(tag in image.info for tag in ('exif', 'xmp', 'XML:com.adobe.xmp'))
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError, subprocess.SubprocessError):
        abort(400, '无法读取，请选择有效的照片或视频')


def create_app(root):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=secrets.token_bytes(32), SESSION_COOKIE_SAMESITE='Strict',
                      SESSION_COOKIE_NAME='travel_album', MAX_CONTENT_LENGTH=CHUNK)
    files, thumbs, parts = (root / folder for folder in ('originals', 'previews', 'incoming'))
    for folder in (files, thumbs, parts):
        folder.mkdir(parents=True, exist_ok=True)
    def credential(name):
        path = root / name
        if not path.exists():
            path.write_text(secrets.token_urlsafe(12), encoding='ascii')
        value = path.read_text(encoding='ascii').strip()
        if len(value) < 12:
            raise ValueError('访问码至少需要 12 位')
        return value

    code = credential('access.txt')
    admin_code = credential('admin.txt')
    if code == admin_code:
        raise ValueError('管理员码不能与访问码相同')

    def database():
        db = sqlite3.connect(root / 'album.db')
        db.row_factory = sqlite3.Row
        return db

    with closing(database()) as db:
        db.execute('CREATE TABLE IF NOT EXISTS media (id TEXT PRIMARY KEY, name TEXT, kind TEXT, size INTEGER, created TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS motion (id TEXT PRIMARY KEY, cid TEXT, embedded INTEGER)')
        db.execute('CREATE TABLE IF NOT EXISTS albums (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL)')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(media)')}
        for column in ('album', 'trash'):
            if column not in columns:
                db.execute(f'ALTER TABLE media ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0')

    staging = root / 'deleting'
    staging.mkdir(exist_ok=True)

    def finish_deletions(db):
        for path in staging.iterdir():
            if not re.fullmatch(r'[a-f0-9]{64}(?:\.jpg|\.mp4)?', path.name):
                continue
            if db.execute('SELECT 1 FROM media WHERE id=?', (path.stem,)).fetchone():
                path.rename((thumbs if path.suffix else files) / path.name)
            else:
                path.unlink()

    with closing(database()) as db:
        finish_deletions(db)

    uploads = Lock()
    part_locks = [Lock() for _ in range(32)]
    processing = BoundedSemaphore(2)
    receipts = {}
    partial_hashes = {}
    attempts = deque()
    login_lock = Lock()
    last_cleanup = 0

    @app.before_request
    def authorize():
        if request.method == 'POST' and request.headers.get('X-Album') != '1':
            abort(403)
        if request.endpoint not in {'index', 'static', 'login'} and not session.get('user'):
            abort(401, '请输入访问码')

    @app.after_request
    def protect(response):
        response.headers.update({'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
                                 'Referrer-Policy': 'no-referrer', 'Content-Security-Policy':
                                 "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"})
        if request.endpoint == 'static' and response.status_code in (200, 304) and request.path.endswith(('.js', '.css', '.svg')):
            response.headers['Cache-Control'] = 'public, max-age=86400' if 'v' in request.args else 'public, max-age=300'
        if request.endpoint == 'grid' and response.status_code in (200, 304):
            response.headers['Cache-Control'] = 'private, no-cache, must-revalidate'
        if response.status_code == 200 and (response.is_json or request.endpoint == 'index') and response.content_length and response.content_length >= 1024:
            response.vary.add('Accept-Encoding')
            if request.accept_encodings['gzip'] > 0:
                response.set_data(gzip.compress(response.get_data(), compresslevel=3))
                response.headers['Content-Encoding'] = 'gzip'
        return response

    @app.errorhandler(HTTPException)
    def error(exc):
        return {'error': exc.description}, exc.code

    @app.get('/')
    def index():
        static = ROOT / 'static'
        html = (static / 'index.html').read_text(encoding='utf-8')
        for name in ('main.css', 'main.js', 'upload.js', 'logo.svg', 'icons.svg'):
            version = (static / name).stat().st_mtime_ns
            html = html.replace(f'/static/{name}', f'/static/{name}?v={version}')
        if not session.get('user'):
            html = html.replace('<body>', '<body data-guest>')
        else:
            html = html.replace('</head>', '<link rel="preload" href="/items?catalog=1" as="fetch" crossorigin></head>')
        return Response(html, mimetype='text/html')

    @app.post('/login')
    def login():
        request.max_content_length = 1024
        payload = request.get_json()
        candidate = payload.get('code') if isinstance(payload, dict) else None
        with login_lock:
            now = time.monotonic()
            while attempts and attempts[0] < now - 60:
                attempts.popleft()
            if len(attempts) >= 30:
                abort(429, '尝试次数过多，请一分钟后再试')
            valid = isinstance(candidate, str) and candidate.isascii()
            admin = valid and secrets.compare_digest(candidate, admin_code)
            if not admin and (not valid or not secrets.compare_digest(candidate, code)):
                attempts.append(now)
                abort(401, '访问码不正确')
        session['admin'] = admin
        session['user'] = secrets.token_hex(12)
        return items() if 'catalog' in request.args else {'ok': True}

    @app.post('/logout')
    def logout():
        session.clear()
        return {'ok': True}

    def check_album(db, album):
        if type(album) is not int or not 0 <= album < 2**63:
            abort(400, '无效的相册')
        if album and not db.execute('SELECT 1 FROM albums WHERE id=?', (album,)).fetchone():
            abort(404, '相册已删除，请刷新后重试')

    def trash_keys(db):
        return {row['id'] for row in db.execute('SELECT id FROM media WHERE trash=1')}

    def trash_version(keys):
        return hashlib.sha256(''.join(sorted(keys)).encode()).hexdigest()

    def purge(db, keys):
        try:
            finish_deletions(db)
            for key in keys:
                for path in (files / key, thumbs / (key + '.jpg'), thumbs / (key + '.mp4')):
                    if path.exists():
                        path.rename(staging / path.name)
            db.executemany('DELETE FROM motion WHERE id=?', [(key,) for key in keys])
            db.executemany('DELETE FROM media WHERE id=? AND trash=1', [(key,) for key in keys])
            db.commit()
        except (OSError, sqlite3.Error):
            db.rollback()
            finish_deletions(db)
            abort(409, '文件可能正在使用，删除未完成，请稍后重试')
        grid_image.cache_clear()
        for part, (_, result) in list(receipts.items()):
            if result.get('id') in keys:
                receipts.pop(part)
        try:
            finish_deletions(db)
        except OSError:
            abort(503, '记录已删除，部分文件仍在使用，重启服务后会再次清理')
        return {'ok': True}

    @app.post('/manage')
    def manage():
        request.max_content_length = 16384
        payload = request.get_json()
        if not isinstance(payload, dict):
            abort(400)
        action, album = payload.get('action'), payload.get('album')
        if action in ('create', 'move') and not session.get('admin'):
            abort(403, '只有管理员可以创建相册或移动文件')
        if action in ('purge', 'empty') and payload.get('confirm') is not True:
            abort(400, '请确认永久删除')
        with uploads, closing(database()) as db, db:
            if action == 'empty':
                keys = trash_keys(db)
                if not keys or payload.get('version') != trash_version(keys):
                    abort(409, '回收站内容已变化，请刷新后重新确认')
                return purge(db, keys)
            if action == 'create':
                name = payload.get('name')
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 50:
                    abort(400, '相册名需为 1 至 50 个字符')
                try:
                    return {'id': db.execute('INSERT INTO albums(name) VALUES (?)', (name.strip(),)).lastrowid}
                except sqlite3.IntegrityError:
                    abort(409, '相册名已存在')
            if action in ('move', 'remove'):
                check_album(db, album)
            if action == 'remove' and album:
                db.execute('UPDATE media SET album=0 WHERE album=?', (album,))
                db.execute('DELETE FROM albums WHERE id=?', (album,))
                return {'ok': True}
            ids = payload.get('ids')
            if (action not in ('move', 'trash', 'restore', 'purge') or not isinstance(ids, list) or not 1 <= len(ids) <= 100
                    or not all(isinstance(key, str) for key in ids)):
                abort(400)
            linked = pairs(db)
            companions = {**linked, **{movie: still for still, movie in linked.items()}}
            keys = set(ids) | {companions[key] for key in ids if key in companions}
            if action == 'purge':
                if not keys <= trash_keys(db):
                    abort(409, '只能永久删除仍在回收站中的文件，请刷新后重试')
                return purge(db, keys)
            for key in keys:
                if action == 'move':
                    changed = db.execute('UPDATE media SET album=? WHERE id=? AND trash=0', (album, key))
                else:
                    changed = db.execute('UPDATE media SET trash=? WHERE id=?', (action == 'trash', key))
                if not changed.rowcount:
                    abort(404, '文件状态已变化，请刷新后重试')
            return {'ok': True}

    @app.get('/items')
    def items():
        with closing(database()) as db:
            db.execute('BEGIN')
            linked = pairs(db)
            hidden = set(linked.values())
            movie_sizes = {row['id']: row['size'] for row in db.execute("SELECT id, size FROM media WHERE kind='video'")} if linked else {}
            result = []
            for row in db.execute('SELECT media.*, embedded FROM media LEFT JOIN motion USING(id) ORDER BY media.rowid DESC'):
                if row['id'] in hidden:
                    continue
                item = dict(row)
                item['paired'] = row['id'] in linked
                item['downloadSize'] = item['size'] + movie_sizes.get(linked.get(item['id']), 0)
                if item.pop('embedded') or item['paired']:
                    item['kind'] = 'live'
                result.append(item)
            if 'catalog' in request.args:
                albums = [dict(row) for row in db.execute('SELECT * FROM albums ORDER BY id DESC')]
                return {'items': result, 'albums': albums, 'admin': session.get('admin', False),
                        'trashVersion': trash_version(trash_keys(db))}
            return result

    def lookup(key):
        with closing(database()) as db:
            row = db.execute('SELECT * FROM media WHERE id=?', (key,)).fetchone()
        if not row:
            abort(404)
        return row

    @lru_cache(maxsize=256)
    def grid_image(key):
        with Image.open(thumbs / (key + '.jpg')) as image:
            image.thumbnail((384, 384), Image.Resampling.BILINEAR)
            out = io.BytesIO()
            image.save(out, 'JPEG', quality=74)
            return out.getvalue()

    @app.get('/grid/<key>')
    def grid(key):
        lookup(key)
        response = Response(mimetype='image/jpeg')
        response.set_etag('grid1-' + key)
        response.make_conditional(request)
        if response.status_code == 200:
            response.set_data(grid_image(key))
        return response

    @app.get('/thumb/<key>')
    def thumb(key):
        return send_file(thumbs / (lookup(key)['id'] + '.jpg'))

    @app.get('/file/<key>')
    def original(key):
        row = lookup(key)
        return send_file(files / key, download_name=row['name'], as_attachment='download' in request.args)

    @app.get('/motion/<key>')
    def motion(key):
        lookup(key)
        with closing(database()) as db:
            movie = pairs(db).get(key)
            if movie:
                return send_file(files / movie, download_name=lookup(movie)['name'], as_attachment='download' in request.args)
            if db.execute('SELECT 1 FROM motion WHERE id=? AND embedded=1', (key,)).fetchone():
                return send_file(thumbs / (key + '.mp4'), mimetype='video/mp4',
                                 as_attachment='download' in request.args, download_name='motion.mp4')
        abort(404)

    @app.get('/archive')
    def archive():
        bundle = zipstream.ZipStream(sized=True)
        with closing(database()) as db:
            linked = pairs(db)
            if 'album' in request.args:
                album = request.args.get('album', type=int)
                if album != -1:
                    check_album(db, album)
                rows = db.execute('SELECT id, name FROM media WHERE trash=0 AND (?=-1 OR album=?) ORDER BY rowid DESC', (album, album))
                names = {row['id']: row['name'] for row in rows}
                hidden = set(linked.values())
                ids = [key for key in names if key not in hidden]
                if not ids:
                    abort(404, '相册没有可导出的文件')
            else:
                ids = list(dict.fromkeys(request.args.get('ids', '').split(',')))
                if len(ids) > 100:
                    abort(400, '每次最多选择 100 项')
                keys = ids + [linked[key] for key in ids if key in linked]
                slots = ','.join('?' for _ in keys)
                rows = db.execute(f'SELECT id,name FROM media WHERE id IN ({slots})', keys)
                names = {row['id']: row['name'] for row in rows}
                if len(names) != len(set(keys)):
                    abort(404, '文件已删除，请刷新后重试')
        for index, key in enumerate(ids, 1):
            bundle.add_path(files / key, arcname=f'{index:03d}_{names[key]}')
            if key in linked:
                movie = linked[key]
                bundle.add_path(files / movie, arcname=f'{index:03d}_{names[movie]}')
        part = request.args.get('part', type=int)
        filename = f'travel-{part:03d}.zip' if part and 0 < part <= 99999 else 'travel.zip'
        return Response(bundle, mimetype='application/zip', headers={
            'Content-Disposition': f'attachment; filename="{filename}"', 'Content-Length': str(len(bundle))})

    @app.post('/upload/<key>')
    def upload(key):
        nonlocal last_cleanup
        name = request.args.get('name', '')
        ext = Path(name).suffix.lower()
        if (not re.fullmatch('[a-f0-9]{32}', key) or len(name.encode()) > 200 or
                re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]', name) or ext not in IMAGES and ext not in VIDEOS):
            abort(400, '请检查文件名或格式')
        offset = request.args.get('offset', type=int)
        block = request.get_data()
        if not block:
            abort(400, '空文件')
        if offset is None or offset < 0:
            abort(400, '缺少分块位置')
        block_hash = hashlib.sha256(block)
        checksum = block_hash.hexdigest()
        if request.args.get('sha256', checksum) != checksum:
            abort(400, '分块校验失败，请重新上传')
        last = request.args.get('last') == '1'
        total = request.args.get('total', type=int)
        if 'total' in request.args and (not total or total > LIMIT or offset + len(block) > total or
                                        last != (offset + len(block) == total)):
            abort(400, '上传文件大小不匹配')
        part = parts / (session['user'] + key + '.part')
        album = request.args.get('album', type=int) if 'album' in request.args else 0
        signature = (name, offset, checksum, total, last, album)

        def record(response):
            if len(receipts) >= 256:
                receipts.pop(next(iter(receipts)))
            receipts[part] = (signature, response)
            return response

        def duplicate(db, digest):
            check_album(db, album)
            existing = db.execute('SELECT trash,album FROM media WHERE id=?', (digest,)).fetchone()
            if existing and existing['trash']:
                abort(409, '原件在回收站，请先恢复')
            if existing:
                return {'id': digest, 'duplicate': True, 'album': existing['album']}

        with part_locks[int(key[:2], 16) % len(part_locks)]:
            with uploads:
                if part in receipts and receipts[part][0] == signature:
                    return receipts[part][1]
                now = time.time()
                if now - last_cleanup > 600:
                    for stale in parts.glob('*.part'):
                        if now - stale.stat().st_mtime > 3600:
                            stale.unlink(missing_ok=True)
                            receipts.pop(stale, None)
                            partial_hashes.pop(stale, None)
                    last_cleanup = now
                if offset != (part.stat().st_size if part.exists() else 0):
                    abort(409, '上传中断，请重新选择文件')
                if offset + len(block) > LIMIT:
                    part.unlink(missing_ok=True)
                    partial_hashes.pop(part, None)
                    abort(413, '单个文件不能超过 8 GiB')
                if shutil.disk_usage(root).free < 2 * 1024**3 + len(block):
                    abort(507, '服务器磁盘空间不足')
                receipts.pop(part, None)
                running = partial_hashes.pop(part, None)
                with part.open('ab') as out:
                    out.write(block)
                if not last:
                    if offset == 0:
                        running = block_hash
                    elif running is not None:
                        running.update(block)
                    if running is not None:
                        if len(partial_hashes) >= 256:
                            partial_hashes.pop(next(iter(partial_hashes)))
                        partial_hashes[part] = running
                    return record({'offset': part.stat().st_size})
            temp = part.with_suffix('.jpg')
            clip = part.with_suffix('.mp4')
            try:
                if not offset:
                    digest = checksum
                elif running is not None:
                    running.update(block)
                    digest = running.hexdigest()
                else:
                    with part.open('rb') as stream:
                        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                with uploads, closing(database()) as db:
                    existing = duplicate(db, digest)
                    if existing:
                        return record(existing)
                with processing:
                    inspect_motion = preview(part, temp, ext)
                    kind = 'video' if ext in VIDEOS else 'photo'
                    cid, embedded = None, False
                    try:
                        tags = metadata(part) if inspect_motion else {}
                        cid = identifier(tags)
                        if kind == 'photo':
                            embedded = extract_clip(part, clip, tags, FFMPEG)
                    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, IndexError):
                        app.logger.warning('实况识别失败，保留原件：%s', digest)
                with uploads, closing(database()) as db, db:
                    existing = duplicate(db, digest)
                    if existing:
                        return record(existing)
                    if cid or embedded:
                        db.execute('INSERT INTO motion VALUES (?,?,?)', (digest, cid, embedded))
                    if embedded:
                        clip.replace(thumbs / (digest + '.mp4'))
                    db.execute('INSERT INTO media(id,name,kind,size,created,album) VALUES (?,?,?,?,?,?)',
                               (digest, name, kind, part.stat().st_size, datetime.now().isoformat(timespec='seconds'), album))
                    temp.replace(thumbs / (digest + '.jpg'))
                    part.replace(files / digest)
                    db.commit()
                    return record({'id': digest, 'duplicate': False})
            finally:
                part.unlink(missing_ok=True)
                temp.unlink(missing_ok=True)
                clip.unlink(missing_ok=True)

    return app


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--https', action='store_true')
    parser.add_argument('--share', action='store_true')
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args()
    data = ROOT / 'data'
    app = create_app(data)
    tempfile.tempdir = str(data / 'incoming')
    app.config['SESSION_COOKIE_SECURE'] = args.https or args.share
    url = f'http://{args.host}:{args.port}'
    tunnel = None
    if args.share:
        if args.host != '127.0.0.1':
            parser.error('Sharing requires the loopback address')
        tool = ROOT / 'tools' / 'cloudflared.exe'
        if not tool.is_file():
            parser.error('Missing tools/cloudflared.exe. See README.md')
    server = create_server(app, host=args.host, port=args.port, threads=8, max_request_body_size=CHUNK + 1)
    print(f'Access code file: {data / "access.txt"}', flush=True)
    try:
        if args.open:
            os.startfile(data / 'access.txt')
        if args.share:
            print('Share the https://...trycloudflare.com URL printed below. Ctrl+C to stop.', flush=True)
            tunnel = subprocess.Popen([str(tool), 'tunnel', '--no-autoupdate', '--url', url], cwd=ROOT)
        else:
            print(url, flush=True)
            if args.open:
                webbrowser.open(url)
        server.run()
    finally:
        if tunnel and tunnel.poll() is None:
            tunnel.terminate()
            tunnel.wait()

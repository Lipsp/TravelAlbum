import gzip
import hashlib
import io
import struct
import subprocess
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from PIL import Image
from album import create_app, FFMPEG


def photo(color):
    out = io.BytesIO()
    Image.new('RGB', (30, 20), color).save(out, 'JPEG')
    return out.getvalue()


class AlbumTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = create_app(self.root)
        self.app.testing = True
        self.client = self.app.test_client()
        self.headers = {'X-Album': '1'}
        self.code = (self.root / 'access.txt').read_text().strip()
        self.login(self.client)

    def login(self, client):
        self.assertEqual(client.post('/login', json={'code': self.code}, headers=self.headers).status_code, 200)

    def upload(self, data, name='海边.jpg', offset=0, last=1, key=None):
        return self.client.post('/upload/' + (key or uuid4().hex), data=data, headers=self.headers,
                                query_string={'name': name, 'offset': offset, 'last': last})

    def test_private(self):
        guest = self.app.test_client()
        item = self.upload(photo('red')).json['id']
        for url in ['/items', '/file/' + item, '/thumb/' + item, '/archive?ids=' + item]:
            self.assertEqual(guest.get(url).status_code, 401)
        self.assertEqual(guest.post('/login', headers=self.headers, json={'code': 'bad'}).status_code, 401)
        self.assertEqual(guest.post('/upload/x', headers=self.headers).status_code, 401)
        self.assertEqual(self.client.post('/logout').status_code, 403)
        self.client.post('/logout', headers=self.headers)
        self.assertEqual(self.client.get('/items').status_code, 401)

    def test_fast_gallery_and_private_previews(self):
        data = io.BytesIO()
        Image.effect_noise((1600, 1000), 55).convert('RGB').save(data, 'JPEG', quality=92)
        key = self.upload(data.getvalue()).json['id']
        with self.client.get('/thumb/' + key) as full, self.client.get('/grid/' + key) as grid:
            self.assertEqual(grid.status_code, 200)
            self.assertLess(len(grid.data), len(full.data) / 3)
            self.assertLessEqual(max(Image.open(io.BytesIO(grid.data)).size), 384)
            self.assertIn('private', grid.headers['Cache-Control'])
            self.assertNotIn('public', grid.headers['Cache-Control'])
        guest = self.app.test_client()
        self.assertEqual(guest.get('/grid/' + key).status_code, 401)
        self.assertIn(b'data-guest', guest.get('/').data)
        result = guest.post('/login?catalog=1', json={'code':self.code}, headers=self.headers)
        self.assertEqual(result.json['items'][0]['id'], key)
        with self.client.get('/static/main.js') as result:
            self.assertGreater(result.cache_control.max_age, 0)
        with self.client.get('/file/' + key + '?download=1') as result:
            self.assertEqual(result.data, data.getvalue())
            self.assertTrue(result.cache_control.no_store)
        self.manage('trash', ids=[key])
        self.manage('purge', ids=[key], confirm=True)
        self.assertEqual(self.client.get('/grid/' + key).status_code, 404)

    def test_compressed_catalog(self):
        for color in ['red','blue','yellow','green','white','purple']:
            self.upload(photo(color))
        raw = self.client.get('/items?catalog=1')
        compressed = self.client.get('/items?catalog=1', headers={'Accept-Encoding':'gzip'})
        self.assertEqual(compressed.headers.get('Content-Encoding'), 'gzip')
        self.assertEqual(gzip.decompress(compressed.data), raw.data)
        self.assertTrue(compressed.cache_control.no_store)

    def test_two_friends(self):
        data = photo('red')
        key = uuid4().hex
        self.assertEqual(self.upload(data[:50], last=0, key=key).status_code, 200)
        self.assertEqual(self.client.get('/items').json, [])
        first = self.upload(data[50:], offset=50, key=key).json['id']
        self.assertTrue(self.upload(data).json['duplicate'])
        second = self.upload(photo('green')).json['id']
        self.upload(photo('blue'))
        friend = self.app.test_client()
        self.login(friend)
        self.assertEqual(len(friend.get('/items').json), 3)
        with friend.get('/file/' + first + '?download=1') as result:
            self.assertEqual(result.data, data)
        with friend.get('/thumb/' + first) as result:
            self.assertEqual(result.mimetype, 'image/jpeg')
        archive = friend.get('/archive?ids=' + first + ',' + second)
        with zipfile.ZipFile(io.BytesIO(archive.data)) as z:
            self.assertEqual(len(set(z.namelist())), 2)
            self.assertEqual([z.read(n) for n in z.namelist()], [data, photo('green')])

    def test_parallel_duplicate_upload(self):
        payload = photo('purple')
        def send(index):
            client = self.app.test_client()
            self.login(client)
            key = f'{index:02x}' + 'a' * 30
            result = client.post('/upload/' + key, headers=self.headers, data=payload,
                                 query_string={'name':'photo.jpg', 'offset':0, 'last':1})
            self.assertEqual(result.status_code, 200)
            return result.json['duplicate']
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(send, [1, 2])), [False, True])
        self.assertEqual(len(self.client.get('/items').json), 1)
        self.assertFalse(list((self.root / 'incoming').iterdir()))

    def test_chunk_integrity_and_retries(self):
        data = photo('blue')
        url = '/upload/' + uuid4().hex
        def push(offset, body, last, checksum=None):
            return self.client.post(url, data=body, headers=self.headers, query_string={
                'name': 'test.jpg', 'last': last, 'offset': offset, 'total': len(data),
                'sha256': checksum or hashlib.sha256(body).hexdigest()})
        self.assertEqual(push(0, data[:30], 0, 'bad').status_code, 400)
        self.assertEqual(push(0, data[:30], 1).status_code, 400)
        for _ in range(2):
            self.assertEqual(push(0, data[:30], 0).json['offset'], 30)
        for _ in range(2):
            self.assertEqual(push(30, data[30:], 1).json['id'], hashlib.sha256(data).hexdigest())
        self.assertEqual(len(self.client.get('/items').json), 1)

    def test_album_management(self):
        owner = self.app.test_client()
        admin = (self.root / 'admin.txt').read_text().strip()
        owner.post('/login', json={'code': admin}, headers=self.headers)
        def manage(action, **kwargs):
            return owner.post('/manage', json=dict(action=action, **kwargs), headers=self.headers)
        self.assertEqual(self.client.post('/manage', json={'action': 'create', 'name': 'test'}, headers=self.headers).status_code, 403)
        album = manage('create', name='青海').json['id']
        first = self.upload(photo('green')).json['id']
        self.assertEqual(manage('move', ids=[first], album=album).status_code, 200)
        second = self.client.post('/upload/' + uuid4().hex, headers=self.headers, data=photo('blue'),
                                  query_string={'name':'b.jpg', 'album':album, 'offset':0, 'last':1}).json['id']
        self.upload(photo('yellow'))
        with zipfile.ZipFile(io.BytesIO(self.client.get(f'/archive?album={album}').data)) as archive:
            self.assertEqual(len(archive.namelist()), 2)
        self.assertEqual(manage('trash', ids=[second]).status_code, 200)
        with self.client.get('/file/' + second) as result:
            self.assertEqual(result.data, photo('blue'))
        self.assertEqual(sum(item['trash'] for item in self.client.get('/items').json), 1)
        self.assertEqual(self.manage('restore', ids=[second]).status_code, 200)
        self.assertEqual(self.manage('remove', album=album).status_code, 200)
        self.assertEqual([item['album'] for item in self.client.get('/items').json], [0, 0, 0])

    def manage(self, action, **values):
        return self.client.post('/manage', json={'action': action, **values}, headers=self.headers)

    def test_purge_only_trashed(self):
        first = self.upload(photo('red')).json['id']
        second = self.upload(photo('blue')).json['id']
        self.assertEqual(self.manage('trash', ids=[first]).status_code, 200)
        self.assertEqual(self.manage('purge', ids=[first]).status_code, 400)
        self.assertEqual(self.manage('purge', ids=[first, second], confirm=True).status_code, 409)
        self.assertTrue((self.root / 'originals' / first).exists())
        self.assertEqual(self.manage('purge', ids=[first], confirm=True).status_code, 200)
        self.assertFalse((self.root / 'originals' / first).exists())
        self.assertFalse((self.root / 'previews' / (first + '.jpg')).exists())
        self.assertEqual(self.client.get('/file/' + first).status_code, 404)
        self.assertEqual(self.client.get('/archive?ids=' + first).status_code, 404)
        self.assertEqual(self.client.get('/items').json[0]['id'], second)
        self.assertFalse(self.upload(photo('red')).json['duplicate'])

    def test_purge_locked_file_and_restart(self):
        key = self.upload(photo('red')).json['id']
        self.manage('trash', ids=[key])
        original = self.root / 'originals' / key
        preview = self.root / 'previews' / (key + '.jpg')
        with preview.open('rb'):
            self.assertEqual(self.manage('purge', ids=[key], confirm=True).status_code, 409)
        self.assertEqual(original.read_bytes(), photo('red'))
        self.assertEqual(self.client.get('/items').json[0]['trash'], 1)
        original.rename(self.root / 'deleting' / key)
        create_app(self.root)
        self.assertEqual(original.read_bytes(), photo('red'))
        self.assertEqual(self.manage('purge', ids=[key], confirm=True).status_code, 200)
        self.assertFalse(list((self.root / 'deleting').iterdir()))

    def test_empty_checks_snapshot(self):
        first = self.upload(photo('red')).json['id']
        second = self.upload(photo('blue')).json['id']
        self.manage('trash', ids=[first])
        version = self.client.get('/items?catalog=1').json['trashVersion']
        self.manage('trash', ids=[second])
        self.assertEqual(self.manage('empty', version=version, confirm=True).status_code, 409)
        self.assertEqual(self.manage('restore', ids=[first]).status_code, 200)
        version = self.client.get('/items?catalog=1').json['trashVersion']
        self.assertEqual(self.manage('empty', version=version, confirm=True).status_code, 200)
        self.assertEqual([row['id'] for row in self.client.get('/items').json], [first])
        self.assertEqual(self.app.test_client().post('/manage', json={'action':'empty'}, headers=self.headers).status_code, 401)

    def test_reject_bad_files(self):
        self.assertEqual(self.upload(b'bad').status_code, 400)
        self.assertEqual(self.upload(photo('red'), '../x.jpg').status_code, 400)
        self.assertEqual(self.upload(photo('red'), 'x.exe').status_code, 400)
        self.assertEqual(self.upload(b'x', offset=1).status_code, 409)
        self.assertEqual(self.client.get('/items').json, [])

    def test_heic_after_restart(self):
        out = io.BytesIO()
        Image.new('RGB', (120, 80), 'blue').save(out, format='HEIF')
        key = self.upload(out.getvalue(), '手机.heic').json['id']
        restarted = create_app(self.root).test_client()
        restarted.set_cookie('travel_album', self.client.get_cookie('travel_album').value)
        self.assertEqual(restarted.get('/items').status_code, 401)
        self.login(restarted)
        with restarted.get('/file/' + key) as result:
            self.assertEqual(result.data, out.getvalue())
        with restarted.get('/thumb/' + key) as result:
            self.assertEqual(Image.open(io.BytesIO(result.data)).format, 'JPEG')

    def movie(self, cid):
        path = self.root / 'live.mov'
        subprocess.run([FFMPEG, '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=64x64:d=1',
                        '-metadata', 'com.apple.quicktime.content.identifier=' + cid,
                        '-movflags', 'use_metadata_tags', str(path)], check=True)
        return path.read_bytes()

    def test_live_pair(self):
        cid = str(uuid4())
        movie = self.movie(cid)
        self.upload(movie, 'photo.mov')
        self.upload(photo('green'), 'photo.jpg')
        self.assertEqual(len(self.client.get('/items').json), 2)
        exif = Image.Exif()
        note = b'Apple iOS\x00\x00\x01MM' + struct.pack('>HHHIII', 1, 17, 2, 37, 32, 0) + cid.upper().encode() + b'\0'
        exif[34665] = {37500: note}
        output = io.BytesIO()
        Image.new('RGB', (32, 32), 'yellow').save(output, 'JPEG', exif=exif)
        still = output.getvalue()
        key = self.upload(still, 'different.jpg').json['id']
        items = self.client.get('/items').json
        self.assertEqual([item['kind'] for item in items], ['live', 'photo'])
        with self.client.get('/motion/' + key) as result:
            self.assertEqual(result.data, movie)
        with zipfile.ZipFile(io.BytesIO(self.client.get('/archive?ids=' + key).data)) as archive:
            self.assertEqual([archive.read(n) for n in archive.namelist()], [still, movie])
        self.manage('trash', ids=[key])
        self.assertEqual(self.manage('purge', ids=[key], confirm=True).status_code, 200)
        self.assertEqual(len(list((self.root / 'originals').iterdir())), 1)
        self.assertEqual(self.client.get('/motion/' + key).status_code, 404)
        self.assertFalse(self.upload(movie, 'photo.mov').json['duplicate'])

    def test_motion_photo(self):
        movie = self.movie(str(uuid4()))
        xmp = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               '<rdf:Description xmlns:GCamera="http://ns.google.com/photos/1.0/camera/" GCamera:MicroVideo="1" '
               f'GCamera:MicroVideoOffset="{len(movie)}"/></rdf:RDF></x:xmpmeta>')
        output = io.BytesIO()
        Image.new('RGB', (32, 32), 'red').save(output, 'JPEG', xmp=xmp.encode())
        original = output.getvalue() + movie
        key = self.upload(original).json['id']
        self.assertEqual(self.client.get('/items').json[0]['kind'], 'live')
        with self.client.get('/motion/' + key) as result:
            self.assertEqual(result.data, movie)
        with self.client.get('/file/' + key) as result:
            self.assertEqual(result.data, original)
        self.manage('trash', ids=[key])
        self.assertEqual(self.manage('purge', ids=[key], confirm=True).status_code, 200)
        self.assertFalse((self.root / 'previews' / (key + '.mp4')).exists())

    def test_video(self):
        movie = self.root / 'test.mp4'
        subprocess.run([FFMPEG, '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=64x64:d=1', str(movie)], check=True)
        data = movie.read_bytes()
        key = self.upload(data, movie.name).json['id']
        with self.client.get('/file/' + key, headers={'Range': 'bytes=0-15'}) as result:
            self.assertEqual(result.status_code, 206)
            self.assertEqual(result.data, data[:16])
        self.assertEqual(self.upload(b'fake', 'fake.mp4').status_code, 400)

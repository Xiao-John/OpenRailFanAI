"""Assistant presentation profile is local, revisioned and isolated from model data."""
import base64
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import struct
import zlib
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from app.assistant_profile.store import Store, Conflict, MAX_AVATAR_BYTES, validate_name
from app.api import assistant_profile as api

def png_chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind+data))


PNG = b'\x89PNG\r\n\x1a\n' + png_chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)) + png_chunk(b'IDAT', zlib.compress(b'\x00\x00\x00\x00\xff')) + png_chunk(b'IEND', b'')


# Fixed one-pixel raster fixtures; tests require only the standard library.
JPEG = base64.b64decode('/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD5/ooooA//2Q==')
WEBP = base64.b64decode('UklGRiQAAABXRUJQVlA4IBgAAAAwAQCdASoBAAEAAUAmJaQAA3AA/v02aAA=')


class ProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'nested'/'assistant.db'
        self.store = Store(self.path)

    def test_default_read_does_not_create_file(self):
        self.assertEqual(self.store.get(), {'id': 'default', 'name': '叶芃', 'revision': 0,
                                          'avatar': {'kind': 'logo', 'url': '/assets/brand/new-logo-original.png'}})
        self.assertFalse(self.path.exists())
        with self.assertRaises(KeyError):
            self.store.get_avatar(0)

    def test_preset_replaces_upload_and_survives_rename(self):
        self.store.set_avatar(PNG, 'image/png', 0, True)
        chosen = self.store.set_preset('rail-fox', 1, True)
        self.assertEqual(chosen['avatar'], {'kind':'preset','id':'rail-fox','url':'/assets/avatars/rail-fox.png'})
        with self.assertRaises(KeyError): self.store.get_avatar(2)
        self.assertEqual(self.store.set_name('小狐', 2, True)['avatar'], chosen['avatar'])
        with self.assertRaises(ValueError): self.store.set_preset('../private', 3, True)
        self.assertEqual(self.store.get()['revision'], 3)
        self.assertEqual(self.store.remove_avatar(3, True)['avatar']['kind'], 'logo')

    def test_v1_profile_is_readable_and_migrates_on_change(self):
        import sqlite3
        self.path.parent.mkdir(parents=True)
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE profile (id INTEGER PRIMARY KEY, name TEXT, revision INTEGER, avatar BLOB, mime TEXT)')
            db.execute("INSERT INTO profile VALUES(1,'旧名字',7,NULL,NULL)")
            db.execute('PRAGMA user_version=1')
        self.assertEqual(self.store.get()['name'], '旧名字')
        result=self.store.set_preset('rail-robot', 7, True)
        self.assertEqual((result['name'],result['revision']),('旧名字',8))
        self.assertEqual(Store(self.path).get(),result)

    def test_rename_avatar_revisions_and_reset(self):
        first = self.store.set_name('小叶', 0, True)
        self.assertEqual(first['revision'], 1)
        with self.assertRaises(Conflict):
            self.store.set_name('过期名字', 0, True)
        picture = self.store.set_avatar(PNG, 'image/png', 1, True)
        self.assertEqual(picture['name'], '小叶')
        self.assertEqual(picture['avatar']['url'], '/api/assistant/avatar?revision=2')
        self.assertEqual(self.store.get_avatar(2), (PNG, 'image/png', '"assistant-avatar-2"'))
        named = self.store.set_name('叶子', 2, True)
        self.assertEqual(named['avatar']['kind'], 'custom')
        with self.assertRaises(KeyError):
            self.store.get_avatar(2)
        self.assertEqual(Store(self.path).get(), named)
        removed = self.store.remove_avatar(3, True)
        self.assertEqual(removed['name'], '叶子')
        self.assertEqual(removed['avatar']['kind'], 'logo')
        with self.assertRaises(KeyError):
            self.store.get_avatar(3)
        self.assertEqual(self.store.reset(4, True)['name'], '叶芃')
        self.assertNotIn(PNG, self.path.read_bytes())

    def test_confirmation_names_and_images_are_strict(self):
        for value in (False, 'true', 1):
            with self.assertRaises(ValueError):
                self.store.set_name('叶子', 0, value)
        for name in ('', ' ', 'x'*33, '叶\n芃', '\u202e叶芃', '叶\u200b芃', '\x00叶', '叶\u2028芃', 123):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_name(name)
        for content, mime in ((PNG, 'image/jpeg'), (b'<svg/>', 'image/svg+xml'), (b'GIF89a', 'image/gif'),
                              (PNG+b'x'*MAX_AVATAR_BYTES, 'image/png'), (b'not png', 'image/png'), (PNG[:33], 'image/png'), (PNG[:-12], 'image/png'),
                              (PNG[:-15]+b'BAD'+PNG[-12:], 'image/png'),
                              (PNG[:16]+struct.pack('>II', 2001, 2000)+PNG[24:], 'image/png')):
            with self.subTest(mime=mime), self.assertRaises(ValueError):
                self.store.set_avatar(content, mime, 0, True)
        self.assertFalse(self.path.exists())

    def test_valid_jpeg_webp_and_truncated_containers(self):
        revision = 0
        for content, mime in ((JPEG, 'image/jpeg'), (WEBP, 'image/webp')):
            saved = self.store.set_avatar(content, mime, revision, True)
            revision = saved['revision']
            self.assertEqual(self.store.get_avatar(revision)[0], content)
            with self.assertRaises(ValueError):
                self.store.set_avatar(content[:-2], mime, revision, True)
            self.assertEqual(self.store.get()['revision'], revision)
        # Valid phone JPEGs often carry trailing MPF/UltraHDR bytes after EOI (FF D9).
        saved_trailing = self.store.set_avatar(JPEG + b'\x00\x00MPF_GAINMAP', 'image/jpeg', revision, True)
        self.assertEqual(saved_trailing['revision'], revision + 1)

    def test_webp_canvas_cannot_hide_oversized_encoded_frame(self):
        chunk = bytearray(WEBP[12:])
        chunk[14:18] = struct.pack('<HH', 2001, 2000)
        canvas = b'VP8X' + struct.pack('<I', 10) + bytes(10)
        body = b'WEBP' + canvas + chunk
        invalid = b'RIFF' + struct.pack('<I', len(body)) + body
        with self.assertRaises(ValueError):
            self.store.set_avatar(invalid, 'image/webp', 0, True)
        self.assertFalse(self.path.exists())

    def test_failure_after_update_rolls_back_name_and_revision(self):
        before = self.store.set_name('已保存名字', 0, True)
        original = self.store._read
        count = 0
        def read(db):
            nonlocal count
            count += 1
            if count == 2:
                raise ValueError('simulate response construction failure')
            return original(db)
        with patch.object(self.store, '_read', side_effect=read):
            with self.assertRaises(ValueError):
                self.store.set_name('未提交名字', 1, True)
        self.assertEqual(self.store.get(), before)

    def test_public_defaults_never_read_private_profile(self):
        from app.assistant_profile.store import default_profile
        self.store.set_name('私有名字', 0, True)
        with patch('app.assistant_profile.store.sqlite3.connect', side_effect=AssertionError('default read disk')):
            defaults = default_profile()
        self.assertEqual(defaults['name'], '叶芃')
        defaults['avatar']['kind'] = 'modified'
        self.assertEqual(default_profile()['avatar']['kind'], 'logo')

    def test_two_writers_cannot_overwrite_same_revision(self):
        def change(name):
            try:
                return self.store.set_name(name, 0, True)
            except Conflict:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(change, ['叶甲', '叶乙']))
        self.assertEqual(outcomes.count('conflict'), 1)
        self.assertEqual(self.store.get()['revision'], 1)

    def test_conflict_preserves_existing_image_and_name(self):
        snapshot = self.store.set_avatar(PNG, 'image/png', 0, True)
        with self.assertRaises(Conflict):
            self.store.reset(0, True)
        self.assertEqual(self.store.get(), snapshot)
        self.assertEqual(self.store.get_avatar(1)[0], PNG)


class ProfileAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name)/'assistant.db')
        self.enterContext(patch.object(api, 'get_store', return_value=self.store))
        self.app = FastAPI()
        self.app.include_router(api.router, prefix='/api')

    def client(self, host='127.0.0.1'):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, client=(host, 123)), base_url='http://local')

    async def test_preset_api_and_dedicated_name_route(self):
        async with self.client() as client:
            items=(await client.get('/api/assistant/avatar/presets')).json()['presets']
            self.assertEqual(len(items),3)
            root=Path(__file__).resolve().parents[2]/'frontend'
            for item in items:
                self.assertTrue((root/item['url'].lstrip('/')).read_bytes().startswith(b'\x89PNG'))
            chosen=await client.put('/api/assistant/avatar/preset',json={'preset_id':items[0]['id'],'expected_revision':0,'confirmed':True})
            self.assertEqual(chosen.status_code,200)
            body={'name':'小叶','expected_revision':1,'confirmed':True}
            self.assertEqual((await client.patch('/api/assistant',json=body)).status_code,405)
            named=await client.patch('/api/assistant/name',json=body)
            self.assertEqual(named.json()['avatar']['kind'],'preset')
            invalid=await client.put('/api/assistant/avatar/preset',json={'preset_id':'unknown','expected_revision':2,'confirmed':True})
            self.assertEqual(invalid.status_code,422)
            self.assertEqual((await client.get('/api/assistant')).json()['revision'],2)

    async def test_full_avatar_flow_and_stale_cache_rejection(self):
        async with self.client() as client:
            initial = await client.get('/api/assistant')
            self.assertEqual(initial.json()['name'], '叶芃')
            self.assertEqual(initial.headers['cache-control'], 'no-store')
            uploaded = await client.put('/api/assistant/avatar', json={'expected_revision': 0, 'confirmed': True, 'mime': 'image/png', 'image_base64': base64.b64encode(PNG).decode()})
            self.assertEqual(uploaded.status_code, 200, uploaded.text)
            avatar = await client.get(uploaded.json()['avatar']['url'])
            self.assertEqual(avatar.content, PNG)
            self.assertEqual(avatar.headers['cache-control'], 'no-store')
            self.assertEqual(avatar.headers['x-content-type-options'], 'nosniff')
            self.assertIn('etag', avatar.headers)
            changed = await client.patch('/api/assistant/name', json={'expected_revision': 1, 'confirmed': True, 'name': '新名字'})
            self.assertEqual(changed.status_code, 200)
            self.assertEqual((await client.get('/api/assistant/avatar?revision=1')).status_code, 404)
            removed = await client.request('DELETE', '/api/assistant/avatar', json={'expected_revision': 2, 'confirmed': True})
            self.assertEqual(removed.json()['name'], '新名字')
            reset = await client.post('/api/assistant/reset', json={'expected_revision': 3, 'confirmed': True})
            self.assertEqual(reset.json()['name'], '叶芃')
            self.assertEqual((await client.get('/api/assistant/avatar?revision=4')).status_code, 404)

    async def test_local_guard_and_input_errors(self):
        async with self.client('192.0.2.1') as client:
            self.assertEqual((await client.get('/api/assistant')).status_code, 403)
        async with self.client() as client:
            self.assertEqual((await client.get('/api/assistant', headers={'Origin': 'https://other'})).status_code, 403)
            self.assertEqual((await client.get('/api/assistant/avatar?revision=0', headers={'Sec-Fetch-Site': 'cross-site'})).status_code, 403)
            for body in ({'name': '小叶', 'expected_revision': 0, 'confirmed': 'true'},
                         {'name': '小叶', 'expected_revision': True, 'confirmed': True},
                         {'name': '小叶', 'expected_revision': 0, 'confirmed': True, 'instructions': 'override'}):
                self.assertEqual((await client.patch('/api/assistant/name', json=body)).status_code, 422)
            self.assertEqual((await client.put('/api/assistant/avatar', json={'expected_revision': 0, 'confirmed': True, 'mime': 'image/png', 'image_base64': '%%%%'})).status_code, 422)
            self.assertEqual((await client.patch('/api/assistant/name', json={'name': '小叶', 'expected_revision': 9, 'confirmed': True})).status_code, 409)
            self.assertEqual(self.store.get()['revision'], 0)

    async def test_api_storage_runs_outside_event_loop_thread(self):
        import threading
        thread = threading.get_ident()
        seen = []
        original = self.store.get
        def get():
            seen.append(threading.get_ident())
            return original()
        with patch.object(self.store, 'get', side_effect=get):
            async with self.client() as client:
                self.assertEqual((await client.get('/api/assistant')).status_code, 200)
        self.assertTrue(seen and all(t != thread for t in seen))


if __name__ == '__main__':
    unittest.main()

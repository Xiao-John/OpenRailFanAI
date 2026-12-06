"""Singleton assistant profile with atomic revision checks and local raster assets."""
from contextlib import contextmanager
from pathlib import Path
from .presets import preset
import sqlite3
import struct
import zlib
import unicodedata

DEFAULT_NAME = '叶芃'
DEFAULT_AVATAR_URL = '/assets/brand/new-logo-original.png'
MAX_AVATAR_BYTES = 2 * 1024 * 1024
MAX_AVATAR_PIXELS = 4_000_000
MIME_EXTENSIONS = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp'}


class Conflict(ValueError):
    pass


def validate_name(name):
    if not isinstance(name, str) or not 1 <= len(name) <= 32 or not name.strip():
        raise ValueError('助手名字须为1至32个字符')
    if any(unicodedata.category(char) in {'Cc', 'Cf', 'Zl', 'Zp', 'Cs'} for char in name):
        raise ValueError('助手名字不能包含控制、双向格式或换行字符')
    return name.strip()


def validate_avatar(content, mime):
    if mime not in MIME_EXTENSIONS or not isinstance(content, bytes) or not content or len(content) > MAX_AVATAR_BYTES:
        raise ValueError('头像须为2 MiB以内的PNG、JPEG或WebP图片')
    from app.agent_images import image_info
    info = image_info(content, MIME_EXTENSIONS[mime])
    if info['mime'] != mime or info['width'] * info['height'] > MAX_AVATAR_PIXELS:
        raise ValueError('头像类型不符或超过400万像素')
    _integrity(content, mime, info)
    return info


def _integrity(content, mime, info):
    """Check encoded framing without external decoders or image transcoding."""
    try:
        if mime == 'image/png':
            position, compressed, ended = 8, bytearray(), False
            header = None
            palette = False
            while position < len(content):
                length = struct.unpack('>I', content[position:position+4])[0]
                kind = content[position+4:position+8]
                end = position+12+length
                if end > len(content):
                    raise ValueError('图片数据不完整')
                data = content[position+8:position+8+length]
                checksum = struct.unpack('>I', content[position+8+length:end])[0]
                if zlib.crc32(kind+data) != checksum:
                    raise ValueError('PNG校验失败')
                if kind == b'IHDR':
                    if header is not None or position != 8 or length != 13:
                        raise ValueError('PNG头部无效')
                    header = data
                elif kind == b'PLTE':
                    if not length or length % 3 or length > 768:
                        raise ValueError('PNG调色板无效')
                    palette = True
                elif kind == b'IDAT':
                    compressed.extend(data)
                elif kind == b'IEND':
                    if length or end != len(content):
                        raise ValueError('PNG结束标记无效')
                    ended = True
                position = end
            if not ended or header is None or not compressed:
                raise ValueError('PNG图片数据不完整')
            depth, color, compression, filtering, interlace = header[8:13]
            channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
            depths = {0: (1,2,4,8,16), 2: (8,16), 3: (1,2,4,8), 4: (8,16), 6: (8,16)}
            if channels is None or depth not in depths[color] or compression or filtering or interlace not in (0, 1):
                raise ValueError('PNG编码格式无效')
            if color == 3 and not palette:
                raise ValueError('PNG缺少调色板')
            width, height = info['width'], info['height']
            passes = [(0,0,1,1)] if not interlace else [(0,0,8,8),(4,0,8,8),(0,4,4,8),(2,0,4,4),(0,2,2,4),(1,0,2,2),(0,1,1,2)]
            expected = 0
            strides = []
            for x, y, dx, dy in passes:
                w, h = max(0,(width-x+dx-1)//dx), max(0,(height-y+dy-1)//dy)
                if w and h:
                    stride = (w*channels*depth+7)//8+1
                    expected += stride*h
                    strides.append((stride,h))
            decoder = zlib.decompressobj()
            decoded = decoder.decompress(bytes(compressed), expected+1)
            if len(decoded) != expected or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise ValueError('PNG像素数据长度或压缩流无效')
            position = 0
            for stride, rows in strides:
                for _ in range(rows):
                    if decoded[position] > 4:
                        raise ValueError('PNG滤波数据无效')
                    position += stride
        elif mime == 'image/jpeg':
            position, scanned, ended = 2, False, False
            while position < len(content):
                if content[position] != 255:
                    raise ValueError('JPEG标记无效')
                while position < len(content) and content[position] == 255:
                    position += 1
                marker = content[position]
                position += 1
                if marker == 0xD9:
                    ended = True
                    break
                if marker == 0x01:
                    continue
                length = struct.unpack('>H', content[position:position+2])[0]
                if length < 2 or position+length > len(content):
                    raise ValueError('JPEG段不完整')
                position += length
                if marker == 0xDA:
                    scanned = True
                    start = position
                    while position < len(content):
                        if content[position] != 255:
                            position += 1
                        elif position+1 < len(content) and content[position+1] == 255:
                            position += 1
                        elif position+1 < len(content) and (content[position+1] == 0 or 0xD0 <= content[position+1] <= 0xD7):
                            position += 2
                        else:
                            break
                    if position == start:
                        raise ValueError('JPEG扫描数据为空')
            if not scanned or not ended:
                raise ValueError('JPEG图片数据不完整')
        elif mime == 'image/webp':
            position, image_chunks = 12, 0
            while position < len(content):
                kind = content[position:position+4]
                length = struct.unpack('<I', content[position+4:position+8])[0]
                end = position+8+length+(length % 2)
                if end > len(content):
                    raise ValueError('WebP数据块不完整')
                if kind in (b'VP8 ', b'VP8L', b'ANMF'):
                    if length <= (5 if kind == b'VP8L' else 10):
                        raise ValueError('WebP图像数据不完整')
                    data = content[position+8:position+8+length]
                    if kind == b'VP8 ':
                        if data[3:6] != b'\x9d\x01\x2a':
                            raise ValueError('WebP帧头无效')
                        width, height = (v & 0x3FFF for v in struct.unpack('<HH', data[6:10]))
                    elif kind == b'VP8L':
                        if data[0] != 0x2f:
                            raise ValueError('WebP帧头无效')
                        bits = int.from_bytes(data[1:5], 'little')
                        width, height = (bits & 0x3FFF)+1, ((bits >> 14) & 0x3FFF)+1
                    else:
                        if length < 16:
                            raise ValueError('WebP动画帧头无效')
                        width, height = int.from_bytes(data[6:9], 'little')+1, int.from_bytes(data[9:12], 'little')+1
                    if not width or not height or width > info['width'] or height > info['height'] or width*height > MAX_AVATAR_PIXELS:
                        raise ValueError('WebP帧大小超出头像范围')
                    image_chunks += 1
                position = end
            if position != len(content) or not image_chunks:
                raise ValueError('WebP缺少图像数据')
    except (IndexError, struct.error, zlib.error):
        raise ValueError('头像编码损坏或不完整') from None


def default_profile():
    """Fresh public defaults; never consult device preferences or storage."""
    return {'id': 'default', 'name': DEFAULT_NAME, 'revision': 0,
            'avatar': {'kind': 'logo', 'url': DEFAULT_AVATAR_URL}}


def get_store():
    from app.config import get_settings
    from app.data.dict import db_path
    configured = getattr(get_settings(), 'assistant_profile_path', '')
    return Store(Path(configured) if configured else db_path().parent / 'assistant_profile.db')


class Store:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connection(self, write=False):
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=10)
            db.execute('PRAGMA secure_delete=ON')
        else:
            db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute('BEGIN IMMEDIATE')
                    version = db.execute('PRAGMA user_version').fetchone()[0]
                    if version not in (0, 1, 2):
                        raise ValueError('助手档案数据库版本不受支持')
                    if version == 0:
                        db.execute('CREATE TABLE profile (id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL, revision INTEGER NOT NULL, avatar BLOB, mime TEXT)')
                        db.execute('INSERT INTO profile VALUES(1,?,0,NULL,NULL)', (DEFAULT_NAME,))
                        db.execute('PRAGMA user_version=1')
                        version = 1
                    if version == 1:
                        db.execute('ALTER TABLE profile ADD COLUMN preset_id TEXT')
                        db.execute('PRAGMA user_version=2')
                else:
                    db.execute('BEGIN')
                yield db
        finally:
            db.close()

    @staticmethod
    def _snapshot(row=None):
        if row is None:
            return default_profile()
        revision = row['revision']
        avatar = {'kind': 'logo', 'url': DEFAULT_AVATAR_URL}
        if row is not None and row['preset_id']:
            item = preset(row['preset_id'])
            avatar = {'kind':'preset', 'id':item['id'], 'url':item['url']}
        elif row is not None and row['has_avatar']:
            avatar = {'kind': 'custom', 'url': f'/api/assistant/avatar?revision={revision}', 'mime': row['mime']}
        return {'id': 'default', 'name': row['name'] if row is not None else DEFAULT_NAME,
                'revision': revision, 'avatar': avatar}

    @staticmethod
    def _read(db):
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            return None
        if version not in (1, 2):
            raise ValueError('助手档案数据库版本不受支持')
        preset_column = 'preset_id' if version == 2 else 'NULL AS preset_id'
        row = db.execute('SELECT name,revision,avatar IS NOT NULL AS has_avatar,mime,' + preset_column + ' FROM profile WHERE id=1').fetchone()
        if row is None:
            raise ValueError('助手档案缺少单例记录')
        return row

    def get(self):
        if not self.path.exists():
            return self._snapshot()
        with self.connection() as db:
            return self._snapshot(self._read(db))

    @staticmethod
    def _confirmation(expected_revision, confirmed):
        if confirmed is not True:
            raise ValueError('请明确确认助手档案变更')
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('需要有效档案修订号')

    def _change(self, expected_revision, confirmed, *, name=None, content=None, mime=None, avatar_change=False, preset_id=None):
        self._confirmation(expected_revision, confirmed)
        with self.connection(write=True) as db:
            row = self._read(db)
            if row['revision'] != expected_revision:
                raise Conflict('助手档案已变化，请重新读取后确认')
            if name is not None:
                db.execute('UPDATE profile SET name=? WHERE id=1', (name,))
            if avatar_change:
                db.execute('UPDATE profile SET avatar=?,mime=?,preset_id=? WHERE id=1', (content, mime, preset_id))
            db.execute('UPDATE profile SET revision=revision+1 WHERE id=1')
            return self._snapshot(self._read(db))

    def set_name(self, name, expected_revision, confirmed):
        return self._change(expected_revision, confirmed, name=validate_name(name))

    def set_avatar(self, content, mime, expected_revision, confirmed):
        validate_avatar(content, mime)
        return self._change(expected_revision, confirmed, content=content, mime=mime, avatar_change=True)

    def set_preset(self, identifier, expected_revision, confirmed):
        item = preset(identifier)
        return self._change(expected_revision, confirmed, avatar_change=True, preset_id=item['id'])

    def remove_avatar(self, expected_revision, confirmed):
        return self._change(expected_revision, confirmed, avatar_change=True)

    def reset(self, expected_revision, confirmed):
        return self._change(expected_revision, confirmed, name=DEFAULT_NAME, avatar_change=True)

    def get_avatar(self, revision):
        if type(revision) is not int or revision < 0:
            raise ValueError('需要有效头像修订号')
        if not self.path.exists():
            raise KeyError('自定义头像不存在')
        with self.connection() as db:
            row = self._read(db)
            if row is None or row['revision'] != revision or not row['has_avatar']:
                raise KeyError('头像不存在或已更新，请重新读取助手档案')
            content = db.execute('SELECT avatar FROM profile WHERE id=1').fetchone()[0]
            return bytes(content), row['mime'], f'"assistant-avatar-{revision}"'

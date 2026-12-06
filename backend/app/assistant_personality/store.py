"""Local Markdown document with transactional revisions and packaged defaults."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import sqlite3
import unicodedata

from app.prompts import load_text

MAX_BYTES = 16 * 1024
FILENAME = 'personality.md'


class Conflict(ValueError):
    pass


def validate_content(content):
    if not isinstance(content, str):
        raise ValueError('人格内容须为Markdown文本')
    content = content.replace('\r\n', '\n').replace('\r', '\n')
    if not content.strip():
        raise ValueError('人格内容不能为空；恢复默认请使用恢复操作')
    if any(unicodedata.category(c) in {'Cc', 'Cs'} and c not in '\n\t' for c in content):
        raise ValueError('人格内容不能包含控制字符或无效字符')
    if len(content.encode('utf-8')) > MAX_BYTES:
        raise ValueError('人格内容最多16 KiB（UTF-8）')
    return content


def _snapshot(content=None, revision=0):
    is_default = content is None
    if is_default:
        content = load_text('personality.md')
    return {'filename': FILENAME, 'content': content, 'revision': revision,
            'is_default': is_default, 'sha256': sha256(content.encode('utf-8')).hexdigest(),
            'max_bytes': MAX_BYTES}


def default_snapshot():
    """Fresh packaged document; never read personal files."""
    return _snapshot()


def get_store():
    from app.config import get_settings
    from app.data.dict import db_path
    configured = getattr(get_settings(), 'assistant_profile_path', '')
    parent = Path(configured).parent if configured else db_path().parent
    return Store(parent / 'assistant_personality.db')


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
            db = sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                version = db.execute('PRAGMA user_version').fetchone()[0]
                if version not in (0, 1):
                    raise ValueError('人格数据库版本不受支持')
                if write and version == 0:
                    db.execute('CREATE TABLE personality (id INTEGER PRIMARY KEY CHECK(id=1), content TEXT, revision INTEGER NOT NULL)')
                    db.execute('INSERT INTO personality VALUES(1,NULL,0)')
                    db.execute('PRAGMA user_version=1')
                yield db
        finally:
            db.close()

    @staticmethod
    def _read(db):
        if db.execute('PRAGMA user_version').fetchone()[0] == 0:
            return default_snapshot()
        row = db.execute('SELECT content,revision FROM personality WHERE id=1').fetchone()
        if row is None:
            raise ValueError('人格数据库缺少文档记录')
        return _snapshot(row['content'], row['revision'])

    def get(self):
        if not self.path.exists():
            return default_snapshot()
        with self.connection() as db:
            return self._read(db)

    def _change(self, content, expected_revision, confirmed):
        if confirmed is not True:
            raise ValueError('请明确确认人格变更')
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('需要有效人格修订号')
        with self.connection(write=True) as db:
            before = self._read(db)
            if before['revision'] != expected_revision:
                raise Conflict('人格已变化，请重新读取后确认')
            db.execute('UPDATE personality SET content=?,revision=revision+1 WHERE id=1', (content,))
            return self._read(db)

    def save(self, content, expected_revision, confirmed):
        return self._change(validate_content(content), expected_revision, confirmed)

    def reset(self, expected_revision, confirmed):
        return self._change(None, expected_revision, confirmed)

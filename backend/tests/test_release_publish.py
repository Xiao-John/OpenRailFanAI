"""Offline regression tests for the release script's source-publication boundary."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    'release_publish', REPO_ROOT / 'scripts/release/publish.py')
PUBLISH = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(PUBLISH)


class ReleaseVersionCommitTests(unittest.TestCase):
    VERSION = '0.1.34'

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / 'VERSION').write_text('0.1.33\n')

    def test_clean_tree_commits_only_generated_version(self):
        calls = []

        def fake_git(*args):
            calls.append(args)
            return {
                ('status', '--porcelain'): '',
                ('add', '--', 'VERSION'): '',
                ('diff', '--cached', '--name-only', '-z'): 'VERSION\0',
                ('show', ':VERSION'): self.VERSION,
                ('diff', '--cached', '--check'): '',
                ('commit', '--only', '-m', 'release: prepare Main 0.1.34', '--', 'VERSION'): '',
                ('show', 'HEAD:VERSION'): self.VERSION,
            }[args]

        with patch.object(PUBLISH, 'ROOT', self.root), patch.object(PUBLISH, 'git', fake_git):
            PUBLISH.commit_release_version(self.VERSION)

        self.assertEqual((self.root / 'VERSION').read_text(), self.VERSION + '\n')
        self.assertIn(('add', '--', 'VERSION'), calls)
        self.assertIn(
            ('commit', '--only', '-m', 'release: prepare Main 0.1.34', '--', 'VERSION'), calls)
        self.assertIn(('show', 'HEAD:VERSION'), calls)
        self.assertNotIn(('add', '-A'), calls)

    def test_dirty_tree_is_rejected_before_version_write(self):
        def fake_git(*args):
            self.assertEqual(args, ('status', '--porcelain'))
            return '?? local-credentials.txt'

        with patch.object(PUBLISH, 'ROOT', self.root), patch.object(PUBLISH, 'git', fake_git):
            with self.assertRaisesRegex(RuntimeError, '未提交改动'):
                PUBLISH.commit_release_version(self.VERSION)

        self.assertEqual((self.root / 'VERSION').read_text(), '0.1.33\n')

    def test_unexpected_staged_path_is_rejected(self):
        def fake_git(*args):
            return {
                ('status', '--porcelain'): '',
                ('add', '--', 'VERSION'): '',
                ('diff', '--cached', '--name-only', '-z'): 'VERSION\0local-credentials.txt\0',
            }[args]

        with patch.object(PUBLISH, 'ROOT', self.root), patch.object(PUBLISH, 'git', fake_git):
            with self.assertRaisesRegex(RuntimeError, '待提交文件以外'):
                PUBLISH.commit_release_version(self.VERSION)

    def test_altered_staged_version_is_rejected(self):
        def fake_git(*args):
            return {
                ('status', '--porcelain'): '',
                ('add', '--', 'VERSION'): '',
                ('diff', '--cached', '--name-only', '-z'): 'VERSION\0',
                ('show', ':VERSION'): self.VERSION + '\nsk-example-credential',
            }[args]

        with patch.object(PUBLISH, 'ROOT', self.root), patch.object(PUBLISH, 'git', fake_git):
            with self.assertRaisesRegex(RuntimeError, '脚本生成内容不一致'):
                PUBLISH.commit_release_version(self.VERSION)

    def test_current_version_needs_no_commit(self):
        calls = []

        def fake_git(*args):
            calls.append(args)
            return {
                ('status', '--porcelain'): '',
                ('add', '--', 'VERSION'): '',
                ('diff', '--cached', '--name-only', '-z'): '',
            }[args]

        with patch.object(PUBLISH, 'ROOT', self.root), patch.object(PUBLISH, 'git', fake_git):
            PUBLISH.commit_release_version(self.VERSION)

        self.assertFalse(any(args[0] == 'commit' for args in calls))


if __name__ == '__main__':
    unittest.main()

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from directories import absolute_directory, child_directory, parent_directory, directory_listing, home_choices
from protocol import ProtocolError


class DirectoryTest(unittest.TestCase):
    def test_remote_windows_posix_and_unc_are_independent_of_host_os(self):
        self.assertEqual(absolute_directory('D:/code/项目'), 'D:\\code\\项目')
        self.assertEqual(child_directory('D:\\code', '项目 & demo'), 'D:\\code\\项目 & demo')
        self.assertEqual(parent_directory('D:\\code'), 'D:\\')
        self.assertIsNone(parent_directory('D:\\'))
        self.assertEqual(child_directory('/demo', '项目 & demo'), '/demo/项目 & demo')
        self.assertIsNone(parent_directory('/'))
        self.assertIsNone(parent_directory('\\\\server\\share\\'))
        self.assertEqual(parent_directory('\\\\server\\share\\project'), '\\\\server\\share\\')

    def test_reject_relative_paths_and_escaping_server_entries(self):
        for path in ('', 'project', 'D:relative', '\\rooted', '~/project', '/bad\npath', '/bad\u202eproject'):
            with self.assertRaises(ProtocolError):
                absolute_directory(path)
        for name in ('..', '/escape', 'bad/name', 'D:\\escape', 'bad\x00name', 'bad\u202e-name'):
            with self.assertRaises(ProtocolError):
                child_directory('/demo', name)
        with self.assertRaises(ProtocolError):
            directory_listing(dict(path='/demo', parent='/', entries=[dict(name='safe', path='/escape', is_dir=True)]))

    def test_realpath_parent_hidden_and_empty_directory(self):
        data = dict(path='/actual/project', parent='/actual', entries=[
            dict(name='src', path='/actual/project/src', is_dir=True),
            dict(name='.config', path='/actual/project/.config', is_dir=True)])
        self.assertEqual(len(directory_listing(data)['items']), 1)
        self.assertEqual(len(directory_listing(data, True)['items']), 2)
        self.assertEqual(directory_listing(dict(path='/empty', parent='/', entries=[]))['items'], [])
        with self.assertRaises(ProtocolError):
            directory_listing({**data, 'parent': '/wrong'})

    def test_directory_bound_and_home_roots_deduplicate(self):
        data = dict(path='/many', parent='/', entries=[dict(name=f'd{i}', path=f'/many/d{i}', is_dir=True) for i in range(250)])
        result = directory_listing(data)
        self.assertEqual(len(result['items']), 200)
        self.assertTrue(result['truncated'])
        result = home_choices(dict(home='C:\\Users\\Demo', recent_roots=['D:\\Code', 'd:\\code']),
                              [dict(metadata=dict(cwd='D:\\Code'))])
        self.assertEqual(len([x for x in result if x['path'].lower() == 'd:\\code']), 1)
        self.assertTrue({'C:\\', 'D:\\'} <= {x['path'].upper() for x in result})

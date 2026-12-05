import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from backend import LibraryStore
from scanner import scan_folder
from worker import Worker


ENTRY = "bl_info = {'name': 'Example'}\ndef register(): pass\ndef unregister(): pass\n"


class PythonAddonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_scan_finds_entry_points_and_skips_package_internals(self):
        (self.root / 'single.py').write_text(ENTRY)
        (self.root / 'ordinary.py').write_text('print(123)')
        folder = self.root / 'package'
        folder.mkdir()
        (folder / '__init__.py').write_text(ENTRY)
        (folder / 'internal.py').write_text(ENTRY)
        (self.root / 'incomplete.py').write_text("bl_info = {'name': 'Incomplete'}")
        found = {Path(p.path).name: p for p in scan_folder(self.root)}
        self.assertEqual(set(found), {'single.py', 'package', 'incomplete.py'})
        self.assertEqual(found['single.py'].package_id, 'single')
        self.assertEqual(found['package'].package_id, 'package')
        self.assertEqual(found['incomplete.py'].kind, 'Unknown')

    def test_folder_is_staged_with_all_supporting_files(self):
        folder = self.root / 'package'
        (folder / 'data').mkdir(parents=True)
        (folder / '__init__.py').write_text(ENTRY)
        (folder / 'data' / 'example.txt').write_text('content')
        package = scan_folder(self.root)[0]
        worker = Worker('install', 'blender.exe', LibraryStore(self.root / 'store.json'), enable=False)
        def mutate(op, **kwargs):
            with zipfile.ZipFile(kwargs['path']) as archive:
                self.assertEqual(set(archive.namelist()), {'package/__init__.py', 'package/data/example.txt'})
                self.assertEqual(archive.read('package/data/example.txt'), b'content')
        with patch.object(worker, 'mutate', side_effect=mutate), patch.object(worker, 'inventory', return_value={'modules': {'package': {'path': str(folder)}}}):
            worker.install(package, {'modules': {}, 'repos': [], 'libraries': []})

    def test_single_file_is_passed_directly_to_blender(self):
        source = self.root / 'single.py'
        source.write_text(ENTRY)
        package = scan_folder(self.root)[0]
        worker = Worker('install', 'blender.exe', LibraryStore(self.root / 'store.json'), enable=False)
        with patch.object(worker, 'mutate') as mutate, patch.object(worker, 'inventory', return_value={'modules': {'single': {'path': str(source)}}}):
            worker.install(package, {'modules': {}, 'repos': [], 'libraries': []})
        mutate.assert_called_once_with('legacy-install', path=str(source), module='single', replace=False)


if __name__ == '__main__':
    unittest.main()

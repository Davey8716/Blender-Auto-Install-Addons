import tempfile
import unittest
import zipfile
from pathlib import Path

from backend import LibraryStore, file_hash
from scanner import inspect_archive


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = LibraryStore(self.root / 'manifest.json')

    def package(self, name='assets.zip', extra=None):
        path = self.root / name
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('assets/material.blend', b'fixture')
            if extra:
                archive.writestr(extra, b'escape')
        return inspect_archive(path)

    def test_install_deduplicate_and_unregister_ownership(self):
        package = self.package()
        path, extracted = self.store.extract(package, self.root / 'libraries', False)
        self.assertTrue(extracted)
        self.assertTrue((Path(path) / 'assets/material.blend').exists())
        duplicate = self.root / 'copy.zip'
        duplicate.write_bytes(Path(package.path).read_bytes())
        self.assertEqual(inspect_archive(duplicate).package_id, package.package_id)
        self.assertEqual(self.store.extract(package, self.root / 'other', False), (path, False))
        self.assertIsNotNone(self.store.managed(path))
        self.store.delete(path)
        self.assertFalse(Path(path).exists())
        self.assertIsNone(self.store.find(package.package_id))

    def test_archive_traversal_never_writes_outside_staging(self):
        package = self.package(extra='../../escape.txt')
        with self.assertRaisesRegex(RuntimeError, 'Unsafe path'):
            self.store.extract(package, self.root / 'libraries', False)
        self.assertFalse((self.root / 'escape.txt').exists())
        self.assertEqual(self.store.load(), {})

    def test_unowned_collision_is_retained(self):
        package = self.package()
        root = self.root / 'libraries'
        destination = root / ('assets_' + package.package_id[:10])
        destination.mkdir(parents=True)
        (destination / 'keep.txt').write_text('keep')
        with self.assertRaisesRegex(RuntimeError, 'not owned'):
            self.store.extract(package, root, True)
        self.assertTrue((destination / 'keep.txt').exists())

    def test_delete_external_folder_rejected(self):
        with self.assertRaisesRegex(RuntimeError, 'Only folders'):
            self.store.delete(self.root)

    def test_modified_managed_path_rejected(self):
        package = self.package()
        self.store.extract(package, self.root / 'libraries', False)
        record = self.store.find(package.package_id)
        record['path'] = str(self.root)
        with self.assertRaisesRegex(RuntimeError, 'Refusing'):
            self.store.validate(record)


if __name__ == '__main__':
    unittest.main()

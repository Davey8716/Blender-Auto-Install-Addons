import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import LibraryStore
from scanner import Package
from worker import Worker


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = LibraryStore(Path(self.temporary.name) / 'manifest.json')
        self.package = Package('sample.zip', 'Sample', 'Legacy', 'sample')
        self.inventory = {'modules': {'sample': {'enabled': False, 'loaded': False}}, 'repos': [], 'libraries': []}

    @patch('worker.blender_call')
    def test_installed_disabled_is_enabled_without_reinstalling(self, call):
        worker = Worker('install', 'blender.exe', self.store)
        with patch.object(worker, 'verify_enabled'):
            result = worker.install(self.package, self.inventory)
        self.assertIn('Enabled existing', result)
        call.assert_called_once_with('blender.exe', 'enable', gui=True, module='sample')

    @patch('worker.blender_call')
    def test_already_enabled_is_left_alone(self, call):
        self.inventory['modules']['sample']['enabled'] = True
        worker = Worker('install', 'blender.exe', self.store)
        self.assertIn('Already enabled', worker.install(self.package, self.inventory))
        call.assert_not_called()

    @patch('worker.blender_call', side_effect=RuntimeError('registration failed'))
    def test_enable_failure_is_distinct_from_installation(self, call):
        worker = Worker('install', 'blender.exe', self.store)
        with self.assertRaisesRegex(RuntimeError, 'Installed, but enabling failed'):
            worker.install(self.package, self.inventory)

    @patch('worker.require_closed')
    @patch('worker.blender_call')
    def test_batch_continues_after_individual_failure(self, call, closed):
        call.return_value = self.inventory
        worker = Worker('install', 'blender.exe', self.store,
                        selected=[(0, self.package), (1, self.package)])
        results = []
        worker.result.connect(lambda row, text: results.append((row, text)))
        with patch.object(worker, 'install', side_effect=[RuntimeError('bad archive'), 'Installed']):
            worker.run()
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0][1].startswith('Failed:'))
        self.assertEqual(results[1][1], 'Installed')
        self.assertEqual(call.call_args_list[0].args[1], 'backup')


if __name__ == '__main__':
    unittest.main()

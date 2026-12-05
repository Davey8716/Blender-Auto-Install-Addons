import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from backend import BlenderResultUnknown, BlenderShutdownCrash, InstallDates, LibraryStore
from scanner import Package
from worker import StatusUnavailable, Worker, standalone_addon_archive


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = LibraryStore(Path(self.temporary.name) / 'manifest.json')
        self.package = Package('sample.zip', 'Sample', 'Legacy', 'sample')
        self.inventory = {'modules': {'sample': {'enabled': False, 'loaded': False}}, 'repos': [], 'libraries': []}

    def test_install_dates_persist_and_clear_after_removal(self):
        dates = InstallDates(Path(self.temporary.name) / 'dates.json')
        status = 'Installed, disabled'
        self.assertEqual(dates.display('blender.exe', self.package, status), 'Unknown')
        dates.record('blender.exe', self.package, 'installed/sample')
        displayed = InstallDates(dates.store.filename).display('blender.exe', self.package, status)
        self.assertRegex(displayed, r'^\d{4}-\d\d-\d\d \d\d:\d\d$')
        self.assertEqual(dates.display('other.exe', self.package, status), 'Unknown')
        self.assertEqual(dates.display('blender.exe', self.package, 'Not installed'), '')
        self.assertEqual(dates.display('blender.exe', self.package, 'Multiple installations'), 'Unknown')
        dates.remove('blender.exe', 'installed/sample')
        self.assertEqual(dates.display('blender.exe', self.package, status), 'Unknown')

    def test_date_recorded_before_enabling_failure(self):
        dates = InstallDates(Path(self.temporary.name) / 'dates.json')
        worker = Worker('install', 'blender.exe', self.store, install_dates=dates)
        inventory = {'modules': {}, 'repos': [], 'libraries': []}
        installed = {'modules': {'sample': {'path': 'installed/sample'}}}
        with patch.object(worker, 'inventory', return_value=installed), patch.object(worker, 'mutate', side_effect=[None, RuntimeError('enable failed')]), patch('worker.standalone_addon_archive', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'enabling failed'):
                worker.install(self.package, inventory)
        self.assertNotEqual(dates.display('blender.exe', self.package, 'Installed, disabled'), 'Unknown')

    def test_standalone_addon_stages_without_shared_license(self):
        source = Path(self.temporary.name) / 'source.zip'
        staged = Path(self.temporary.name) / 'staged.zip'
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('sample.py', 'bl_info = {}')
            archive.writestr('license.txt', 'license')
        self.assertTrue(standalone_addon_archive(source, 'sample', staged))
        with zipfile.ZipFile(staged) as archive:
            self.assertEqual(archive.namelist(), ['sample.py'])
        with zipfile.ZipFile(source) as archive:
            self.assertIn('license.txt', archive.namelist())

    def test_standalone_addon_keeps_archives_with_other_files_intact(self):
        source = Path(self.temporary.name) / 'source.zip'
        staged = Path(self.temporary.name) / 'staged.zip'
        with zipfile.ZipFile(source, 'w') as archive:
            for name in ('sample.py', 'license.txt', 'data.json'):
                archive.writestr(name, '')
        self.assertFalse(standalone_addon_archive(source, 'sample', staged))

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

    @patch('worker.require_closed')
    @patch('worker.blender_call')
    def test_live_updates_and_unverified_refresh(self, call, closed):
        worker = Worker('install', 'blender.exe', self.store,
                        selected=[(0, self.package), (1, self.package)])
        events = []
        worker.item_started.connect(lambda row, action: events.append(('start', row)))
        worker.result.connect(lambda row, text: events.append(('result', row, text)))
        worker.inventory_updated.connect(lambda inv: events.append(('inventory', inv)))
        worker.failed.connect(lambda message: events.append(('failed', message)))
        with patch.object(worker, 'install', return_value='Installed'), \
             patch.object(worker, 'inventory', side_effect=[self.inventory, self.inventory, RuntimeError('offline')]):
            worker.run()
        self.assertEqual([event[0] for event in events],
                         ['start', 'result', 'inventory', 'start', 'result', 'result', 'failed'])
        self.assertEqual(events[2][1], self.inventory)
        self.assertIn('Status unavailable:', events[-2][2])

    @patch('worker.require_closed')
    @patch('worker.blender_call')
    def test_cancel_uninstall_stops_between_items(self, call, closed):
        item = {'name': 'Sample', 'kind': 'Legacy', 'module': 'sample', 'path': 'sample',
                'enabled': False, 'loaded': False, 'removable': True}
        inv = {'modules': {'sample': item}, 'repos': [], 'libraries': []}
        worker = Worker('uninstall', 'blender.exe', self.store, selected=[(0, item), (1, item)])
        completed, results = [], []
        worker.completed.connect(completed.append)
        worker.result.connect(lambda row, text: results.append((row, text)))
        with patch.object(worker, 'inventory', return_value=inv), \
             patch.object(worker, 'uninstall', return_value='Uninstalled') as uninstall, \
             patch.object(worker, 'isInterruptionRequested', side_effect=[False, True]):
            worker.run()
        uninstall.assert_called_once()
        self.assertEqual(results, [(0, 'Uninstalled')])
        self.assertTrue(completed[0]['cancelled'])
        self.assertEqual(completed[0]['inventory'], inv)

    @patch('worker.require_closed')
    @patch('worker.blender_call')
    def test_cancel_install_stops_between_items(self, call, closed):
        worker = Worker('install', 'blender.exe', self.store,
                        selected=[(0, self.package), (1, self.package)])
        completed, results = [], []
        worker.completed.connect(completed.append)
        worker.result.connect(lambda row, text: results.append((row, text)))
        with patch.object(worker, 'inventory', return_value=self.inventory), \
             patch.object(worker, 'install', return_value='Installed') as install, \
             patch.object(worker, 'isInterruptionRequested', side_effect=[False, True]):
            worker.run()
        install.assert_called_once()
        self.assertEqual(results, [(0, 'Installed')])
        self.assertTrue(completed[0]['cancelled'])
        self.assertEqual(completed[0]['inventory'], self.inventory)

    @patch('worker.blender_call')
    def test_completed_inventory_survives_shutdown_crash(self, call):
        call.side_effect = BlenderShutdownCrash('inventory', self.inventory, 123, 'crashed')
        worker = Worker('refresh', 'blender.exe', self.store)
        warnings = []
        worker.warning.connect(warnings.append)
        self.assertEqual(worker.inventory(), self.inventory)
        self.assertEqual(call.call_count, 1)
        self.assertIn('shutdown', warnings[0])

    @patch('worker.blender_call')
    def test_crashed_background_inventory_with_registration_failure_uses_interface(self, call):
        inv = {'modules': {'sample': {'enabled': True, 'startup_error': 'GPU unavailable'}}, 'repos': []}
        call.side_effect = [BlenderShutdownCrash('inventory', inv, 123, 'crashed'), self.inventory]
        self.assertEqual(Worker('refresh', 'blender.exe', self.store).inventory(), self.inventory)
        self.assertEqual(call.call_args.kwargs, {'gui': True})

    @patch('worker.blender_call')
    def test_background_registration_failure_falls_back_to_interface(self, call):
        inv = {'modules': {'sample': {'enabled': True, 'startup_error': 'GPU unavailable'}}, 'repos': []}
        call.side_effect = [inv, self.inventory]
        self.assertEqual(Worker('refresh', 'blender.exe', self.store).inventory(), self.inventory)
        self.assertEqual(call.call_args.kwargs, {'gui': True})

    @patch('worker.blender_call')
    def test_completed_operation_with_shutdown_crash_is_verified_and_reported(self, call):
        call.side_effect = BlenderShutdownCrash('enable', {'enabled': True}, 0xc0000005, 'access violation')
        worker = Worker('install', 'blender.exe', self.store)
        with patch.object(worker, 'verify_enabled'):
            result = worker.install(self.package, self.inventory)
        self.assertIn('Enabled existing', result)
        self.assertIn('crashed during shutdown', worker.with_warnings(result))
        self.assertTrue(worker.operation_completed)

    @patch('worker.blender_call', side_effect=BlenderResultUnknown('no reply'))
    def test_unknown_mutation_outcome_is_not_retried(self, call):
        worker = Worker('install', 'blender.exe', self.store)
        with self.assertRaisesRegex(StatusUnavailable, 'status is unknown'):
            worker.install(self.package, self.inventory)
        call.assert_called_once()

    @patch('worker.require_closed')
    @patch('worker.blender_call')
    def test_unverified_result_continues_after_inventory_recovers(self, call, closed):
        call.return_value = self.inventory
        worker = Worker('install', 'blender.exe', self.store,
                        selected=[(0, self.package), (1, self.package), (2, self.package)])
        results, failures = [], []
        worker.result.connect(lambda row, text: results.append((row, text)))
        worker.failed.connect(failures.append)
        def install(package, inv):
            if len(results) == 1:
                worker.operation_completed = True
                raise StatusUnavailable('both checks failed')
            return 'Installed'
        with patch.object(worker, 'install', side_effect=install):
            worker.run()
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0][1], 'Installed')
        self.assertIn('saved state unverified', results[1][1])
        self.assertEqual(results[2][1], 'Installed')
        self.assertEqual(failures, [])

    @patch('worker.require_closed')
    @patch('worker.blender_call')
    def test_backup_shutdown_crash_does_not_stop_batch(self, call, closed):
        call.side_effect = BlenderShutdownCrash('backup', {}, 0xc0000005, 'crashed')
        worker = Worker('install', 'blender.exe', self.store, selected=[(0, self.package)])
        warnings, results = [], []
        worker.warning.connect(warnings.append)
        worker.result.connect(lambda row, text: results.append(text))
        with patch.object(worker, 'inventory', return_value=self.inventory), \
             patch.object(worker, 'install', return_value='Installed'):
            worker.run()
        self.assertIn('Backup completed', warnings[0])
        self.assertEqual(results, ['Installed'])


if __name__ == '__main__':
    unittest.main()

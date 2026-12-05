import os
import unittest
import tempfile
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton, QComboBox
from PySide6.QtTest import QTest
from unittest.mock import Mock

from app import Window
from scanner import Package


class InstallControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        class Controls:
            checked = staticmethod(Window.checked)
            is_installed_status = staticmethod(Window.is_installed_status)
            update_install_control = Window.update_install_control

        self.controls = Controls()
        self.controls.table = Window.make_table(['Select', 'Name', 'Type', 'Status', 'Details', 'Source'])
        self.controls.install = QPushButton()
        self.controls.uninstall = QPushButton()
        self.controls.table.itemChanged.connect(self.controls.update_install_control)
        self.controls.update_install_control()

    def test_missing_blender_executables_are_removed_and_forgotten(self):
        class View:
            add_blender_choice = Window.add_blender_choice
            persist_blender_choices = Window.persist_blender_choices
            prune_blender_choices = Window.prune_blender_choices

        with tempfile.TemporaryDirectory() as directory:
            removed = Path(directory) / 'removed.exe'
            remaining = Path(directory) / 'remaining.exe'
            removed.touch()
            remaining.touch()
            view = View()
            view.blender_choices = QComboBox()
            view.blender_choices.setEditable(True)
            view.settings = Mock()
            view.add_blender_choice(str(removed))
            view.add_blender_choice(str(remaining))
            view.blender_choices.setCurrentText(str(removed))
            removed.unlink()
            view.prune_blender_choices()
            self.assertEqual(view.blender_choices.count(), 1)
            self.assertEqual(view.blender_choices.currentText(), str(remaining))
            view.settings.setValue.assert_any_call('blender', str(remaining))
            view.settings.setValue.assert_any_call('blender_executables', [str(remaining)])
            remaining.unlink()
            view.prune_blender_choices()
            self.assertEqual(view.blender_choices.currentText(), '')
            view.settings.setValue.assert_any_call('blender_executables', [])
            view.add_blender_choice(str(removed))
            self.assertEqual(view.blender_choices.count(), 0)

    def test_selection_and_status_updates(self):
        table = self.controls.table
        button = self.controls.install
        self.assertFalse(button.isEnabled())
        table.setRowCount(2)
        Window.put_row(table, 0, ['Installed', 'Legacy', 'Installed, disabled', '', ''], checked=True)
        Window.put_row(table, 1, ['New', 'Legacy', 'Not installed', '', ''])
        self.assertTrue(button.isEnabled())
        self.assertTrue(self.controls.uninstall.isEnabled())
        table.item(1, 0).setCheckState(Qt.CheckState.Checked)
        self.assertTrue(button.isEnabled())
        table.item(1, 3).setText('Enabled (saved)')
        self.assertTrue(button.isEnabled())
        table.item(0, 3).setText('Not installed')
        self.assertTrue(button.isEnabled())
        Window.select_all(table, False)
        self.assertFalse(button.isEnabled())
        self.assertFalse(self.controls.uninstall.isEnabled())
        Window.select_all(table, True)
        self.assertTrue(button.isEnabled())
        table.setRowCount(0)
        self.controls.update_install_control()
        self.assertFalse(button.isEnabled())

    def test_drag_checks_and_unchecks_rows_without_toggling_again(self):
        table = self.controls.table
        table.setRowCount(4)
        for row in range(4):
            Window.put_row(table, row, ['Sample', 'Legacy', 'Not installed', '', ''], selectable=row != 2)
        table.resize(600, 300)
        table.show()
        self.app.processEvents()
        points = [table.visualItemRect(table.item(row, 0)).center() for row in range(4)]
        QTest.mousePress(table.viewport(), Qt.MouseButton.LeftButton, pos=points[0])
        QTest.mouseMove(table.viewport(), points[3])
        QTest.mouseMove(table.viewport(), points[1])
        QTest.mouseRelease(table.viewport(), Qt.MouseButton.LeftButton, pos=points[1])
        self.assertEqual([Window.checked(table, row) for row in range(4)], [True, True, False, True])
        QTest.mousePress(table.viewport(), Qt.MouseButton.LeftButton, pos=points[3])
        QTest.mouseMove(table.viewport(), points[0])
        QTest.mouseRelease(table.viewport(), Qt.MouseButton.LeftButton, pos=points[0])
        self.assertEqual([Window.checked(table, row) for row in range(4)], [False] * 4)
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=points[1])
        self.assertTrue(Window.checked(table, 1))
        table.close()

    def test_uninstall_control_tracks_installed_selection(self):
        table = self.controls.table
        table.setRowCount(1)
        Window.put_row(table, 0, ['Sample', 'Legacy', 'Not installed', '', ''], checked=True)
        self.assertFalse(self.controls.uninstall.isEnabled())
        table.item(0, 3).setText('Same add-on installed; enabled')
        self.assertTrue(self.controls.uninstall.isEnabled())
        table.item(0, 3).setText('Library folder missing')
        self.assertFalse(self.controls.uninstall.isEnabled())

    def test_cancel_install_requests_interruption(self):
        view = Mock()
        view.worker.isRunning.return_value = True
        view.operation = 'install'
        Window.request_cancel_operation(view)
        view.worker.requestInterruption.assert_called_once()
        view.cancel_uninstall.setEnabled.assert_called_once_with(False)
        view.message.setText.assert_called_once_with('Cancelling install after the current item finishes…')

    def test_installed_status_color_updates(self):
        table = self.controls.table
        table.setRowCount(1)
        Window.put_row(table, 0, ['Installed', 'Legacy', 'Installed, disabled', '', ''])
        status = table.item(0, 3)
        self.assertEqual(status.foreground().color().name(), '#b36b00')
        Window.set_result_text(status, 'Enabled (saved)', is_status=True)
        self.assertEqual(status.foreground().color().name(), '#218838')
        Window.set_result_text(status, 'Not installed', is_status=True)
        self.assertEqual(status.foreground().style(), Qt.BrushStyle.NoBrush)
        Window.set_result_text(status, 'Enabled (saved); startup error', is_status=True)
        self.assertEqual(status.foreground().color().name(), '#c62828')

    def test_live_inventory_updates_duplicate_rows(self):
        class View:
            set_result_text = staticmethod(Window.set_result_text)
            is_installed_status = staticmethod(Window.is_installed_status)
        view = View()
        view.table = Window.make_table(['Select', 'Name', 'Type', 'Status', 'Details', 'Source', 'Date'])
        view.table.setRowCount(2)
        view.packages = [Package('one.zip', 'Sample', 'Legacy', 'sample'),
                         Package('two.zip', 'Sample', 'Legacy', 'sample')]
        for row in range(2):
            Window.put_row(view.table, row, ['Sample', 'Legacy', 'Not installed', '', '', ''])
        view.operation_executable = 'blender.exe'
        view.operation_folder = 'folder'
        view.scan_target = ('blender.exe', 'folder')
        view.store = Mock()
        view.worker = Mock()
        view.save_scan_safely = Mock()
        view.save_inventory = Mock()
        view.install_dates = Mock()
        view.install_dates.display.return_value = 'today'
        inv = {'modules': {'sample': {'name': 'Sample', 'path': 'path', 'removable': True,
                                     'enabled': True, 'loaded': True}}, 'repos': [], 'libraries': []}
        Window.show_item_started(view, 0, 'install')
        Window.update_live_inventory(view, inv)
        for row in range(2):
            self.assertEqual(view.table.item(row, 3).text(), 'Same add-on installed; enabled')
            self.assertEqual(view.table.item(row, 6).text(), 'today')
            self.assertEqual(view.table.item(row, 0).checkState(), Qt.CheckState.Checked)
        self.assertEqual(view.table.item(0, 4).text(), 'Installing…')
        view.worker.start_persisted.set.assert_called_once()
        view.save_inventory.assert_called_once()
        self.assertEqual(view.save_scan_safely.call_count, 2)

    def test_interrupted_snapshot_restores_with_warning(self):
        from dataclasses import asdict
        class View:
            raw_scan_status = staticmethod(Window.raw_scan_status)
            scan_status = staticmethod(Window.scan_status)
            is_installed_status = staticmethod(Window.is_installed_status)
            put_row = staticmethod(Window.put_row)
            restore_scan = Window.restore_scan
        view = View()
        view.blender = Mock()
        view.blender.text.return_value = 'blender.exe'
        view.folder = Mock()
        view.folder.text.return_value = 'folder'
        view.scan_store = Mock()
        package = Package('one.zip', 'Sample', 'Legacy', 'sample')
        view.scan_store.load.return_value = {'blender': 'blender.exe', 'folder': 'folder',
            'packages': [{'package': asdict(package), 'status': 'Not installed', 'last_result': 'Installing…'}]}
        view.table = Window.make_table(['Select', 'Name', 'Type', 'Status', 'Details', 'Source', 'Date'])
        view.install_dates = Mock()
        view.install_dates.display.return_value = ''
        view.set_package_tooltip = Mock()
        view.update_install_control = Mock()
        self.assertTrue(view.restore_scan())
        self.assertIn('Interrupted:', view.table.item(0, 4).text())
        self.assertEqual(view.table.item(0, 3).text(), 'Not installed')

    def test_failed_recovery_refresh_keeps_cached_state(self):
        view = Mock()
        view.busy_controls = []
        view.error = 'Blender unavailable'
        view.recovery_refresh = True
        view.inventory_target = None
        view.operation_executable = 'blender.exe'
        Window.worker_finished(view)
        view.message.setText.assert_called_with('Saved state shown; Blender status could not be verified.')
        view.log.appendPlainText.assert_called_with('Could not refresh Blender status: Blender unavailable')
        view.save_scan.assert_called_once()


if __name__ == '__main__':
    unittest.main()

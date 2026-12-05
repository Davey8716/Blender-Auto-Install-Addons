import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton

from app import Window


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
        self.controls.table.itemChanged.connect(self.controls.update_install_control)
        self.controls.update_install_control()

    def test_selection_and_status_updates(self):
        table = self.controls.table
        button = self.controls.install
        self.assertFalse(button.isEnabled())
        table.setRowCount(2)
        Window.put_row(table, 0, ['Installed', 'Legacy', 'Installed, disabled', '', ''], checked=True)
        Window.put_row(table, 1, ['New', 'Legacy', 'Not installed', '', ''])
        self.assertTrue(button.isEnabled())
        table.item(1, 0).setCheckState(Qt.CheckState.Checked)
        self.assertTrue(button.isEnabled())
        table.item(1, 3).setText('Enabled (saved)')
        self.assertTrue(button.isEnabled())
        table.item(0, 3).setText('Not installed')
        self.assertTrue(button.isEnabled())
        Window.select_all(table, False)
        self.assertFalse(button.isEnabled())
        Window.select_all(table, True)
        self.assertTrue(button.isEnabled())
        table.setRowCount(0)
        self.controls.update_install_control()
        self.assertFalse(button.isEnabled())

    def test_installed_status_color_updates(self):
        table = self.controls.table
        table.setRowCount(1)
        Window.put_row(table, 0, ['Installed', 'Legacy', 'Installed, disabled', '', ''])
        status = table.item(0, 3)
        self.assertEqual(status.foreground().color().name(), '#218838')
        Window.set_result_text(status, 'Not installed', is_status=True)
        self.assertEqual(status.foreground().style(), Qt.BrushStyle.NoBrush)
        Window.set_result_text(status, 'Enabled (saved); startup error', is_status=True)
        self.assertEqual(status.foreground().color().name(), '#c62828')


if __name__ == '__main__':
    unittest.main()

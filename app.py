"""PySide6 desktop interface. Launch with main.py."""
import sys
import os
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QStyle, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget)

from backend import InstallDates, LibraryStore, installed_items, status_for, enablement, key
from worker import Worker
from scanner import Package


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Blender Batch Add-on Installer')
        available = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1900, available.width()), min(1000, available.height()))
        self.setStyleSheet('''
            QPushButton { background-color: #2563a8; color: white; border: 1px solid #1e5088;
                          border-radius: 4px; padding: 6px 14px; }
            QPushButton:hover { background-color: #1e5088; }
            QPushButton:pressed { background-color: #153d6b; }
            QPushButton:disabled { background-color: #7894b2; color: #ffffff; border-color: #7894b2; }
        ''')
        self.settings = QSettings('BlenderBatchInstaller', 'BlenderBatchInstaller')
        location = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
        self.store = LibraryStore(location / 'libraries.json')
        self.inventory_store = LibraryStore(location / 'installed_items.json')
        self.scan_store = LibraryStore(location / 'scanned_items.json')
        self.install_dates = InstallDates(location / 'install_dates.json')
        self.packages, self.items = [], []
        self.scan_target = None
        self.inventory_target = None
        self.worker = None
        self.pending = None
        self.error = None
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        self.inputs = QWidget()
        inputs = QVBoxLayout(self.inputs)
        inputs.setContentsMargins(11, 0, 0, 0)
        self.blender_choices = QComboBox()
        self.blender_choices.setEditable(True)
        self.blender_choices.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        saved = self.settings.value('blender', '', type=str)
        history = self.settings.value('blender_executables', [], type=list)
        for path in [saved, *history, *self.find_blenders()]:
            self.add_blender_choice(path)
        self.blender_choices.setCurrentText(saved or self.default_blender())
        self.blender = self.blender_choices.lineEdit()
        self.path_row(inputs, 'Blender executable', self.blender_choices, self.pick_blender)
        layout.addWidget(self.inputs)
        self.tabs = QTabWidget()
        content = QHBoxLayout()
        content.addWidget(self.tabs, 1)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText('Batch results and Blender error details appear here.')
        self.log.setMinimumWidth(600)
        self.log.setMaximumWidth(700)
        log_layout = QVBoxLayout()
        content.addLayout(log_layout)
        log_layout.addWidget(self.log)
        layout.addLayout(content, 1)
        install_page = QWidget()
        install_layout = QVBoxLayout(install_page)
        self.folder = QLineEdit(self.settings.value('folder', ''))
        self.destination = QLineEdit(self.settings.value('destination', ''))
        self.path_row(install_layout, 'Add-on folder', self.folder, lambda: self.pick_folder(self.folder))
        self.path_row(install_layout, 'Asset destination', self.destination, lambda: self.pick_folder(self.destination))
        self.scan = QPushButton('Scan folder')
        self.scan.clicked.connect(self.start_scan)
        install_layout.addWidget(self.scan, alignment=Qt.AlignmentFlag.AlignLeft)
        self.table = self.make_table(['Select', 'Name', 'Type', 'Status', 'Details / result', 'Source', 'Installed date'])
        self.table.setColumnWidth(6, 140)
        install_layout.addWidget(self.table)
        controls = QHBoxLayout()
        self.selection_buttons(controls, self.table)
        self.enable = QCheckBox('Enable after installation')
        self.enable.setChecked(True)
        self.replace = QCheckBox('Replace installed items')
        controls.addWidget(self.enable)
        controls.addWidget(self.replace)
        self.install = QPushButton('Install selected')
        self.install.setMaximumWidth(130)
        self.install.clicked.connect(self.start_install)
        self.table.itemChanged.connect(self.update_install_control)
        self.update_install_control()
        controls.addWidget(self.install)
        controls.addStretch()
        install_layout.addLayout(controls)
        install_layout.addWidget(QLabel('Asset files must contain marked assets to appear in Blender’s Asset Browser.'))
        self.tabs.addTab(install_page, 'Install from folder')
        installed_page = QWidget()
        installed_layout = QVBoxLayout(installed_page)
        self.installed_table = self.make_table(['Select', 'Name', 'Type', 'Status', 'Details / result', 'Installed path'])
        installed_layout.addWidget(self.installed_table)
        controls = QHBoxLayout()
        self.installed_selection_buttons = self.selection_buttons(controls, self.installed_table)
        self.enable_selected = QPushButton('Enable selected')
        self.enable_selected.clicked.connect(self.start_enable)
        controls.addWidget(self.enable_selected)
        self.delete_files = QCheckBox('Also delete selected app-managed asset folders')
        controls.addWidget(self.delete_files)
        self.uninstall = QPushButton('Uninstall selected')
        self.uninstall.clicked.connect(self.start_uninstall)
        controls.addWidget(self.uninstall)
        installed_layout.addLayout(controls)
        installed_layout.addWidget(QLabel('User-installed items only. Asset files are retained unless deletion is checked.'))
        self.tabs.addTab(installed_page, 'Installed items')
        tab_height = self.tabs.tabBar().sizeHint().height()
        overlap = self.style().pixelMetric(QStyle.PixelMetric.PM_TabBarBaseOverlap, None, self.tabs)
        log_layout.setContentsMargins(0, max(0, tab_height - overlap), 0, 0)
        self.blender.textChanged.connect(self.restore_inventory)
        self.blender.textChanged.connect(self.change_scan_target)
        self.update_installed_controls()
        layout.addWidget(QLabel('Close Blender before changing add-ons or libraries. Preferences are backed up before each batch.'))
        self.message = QLabel('Choose Blender and an add-on folder, then scan the folder.')
        layout.addWidget(self.message)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1)
        layout.addWidget(self.bar)
        self.restore_inventory()
        if not self.restore_scan() and Path(self.folder.text()).is_dir() and self.folder.text().strip() and Path(self.blender.text()).is_file():
            QTimer.singleShot(0, self.start_scan)

    @staticmethod
    def find_blenders():
        root = Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Blender Foundation'
        return [str(path) for path in sorted(root.glob('Blender */blender.exe'), reverse=True) if path.is_file()]

    @classmethod
    def default_blender(cls):
        candidates = cls.find_blenders()
        return candidates[0] if candidates else ''

    def add_blender_choice(self, path):
        if path and not any(os.path.normcase(os.path.normpath(self.blender_choices.itemText(i))) ==
                            os.path.normcase(os.path.normpath(path)) for i in range(self.blender_choices.count())):
            self.blender_choices.addItem(path)

    def remember_blender(self, path):
        self.add_blender_choice(path)
        self.settings.setValue('blender', path)
        self.settings.setValue('blender_executables', [self.blender_choices.itemText(i)
                                                       for i in range(self.blender_choices.count())])

    def path_row(self, layout, label, field, callback):
        row = QHBoxLayout()
        caption = QLabel(label)
        caption.setFixedWidth(120)
        row.addWidget(caption)
        field.setFixedWidth(400)
        row.addWidget(field)
        button = QPushButton('Browse…')
        button.clicked.connect(callback)
        row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)

    @staticmethod
    def make_table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 55), (1, 190), (2, 95), (3, 170), (5, 240)):
            table.setColumnWidth(col, width)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        return table

    def selection_buttons(self, layout, table):
        buttons = []
        for label, checked in [('Select all', True), ('Clear', False)]:
            button = QPushButton(label)
            button.setMaximumWidth(100)
            button.clicked.connect(lambda _=False, t=table, c=checked: self.select_all(t, c))
            layout.addWidget(button)
            buttons.append(button)
        return buttons

    def update_installed_controls(self):
        enabled = bool(self.items) and self.inventory_target == self.blender.text()
        self.tabs.setTabEnabled(1, enabled)
        for widget in [self.installed_table, self.enable_selected, self.delete_files,
                       self.uninstall, *self.installed_selection_buttons]:
            widget.setEnabled(enabled)

    def update_install_control(self, *_):
        self.install.setEnabled(any(
            self.table.item(row, 0) is not None
            and self.checked(self.table, row)
            for row in range(self.table.rowCount())
        ))

    def restore_inventory(self):
        self.items = []
        self.inventory_target = None
        try:
            cached = self.inventory_store.load()
            items = cached.get(key(self.blender.text()), []) if self.blender.text().strip() else []
            if isinstance(items, list) and all(isinstance(item, dict) and
                    all(field in item for field in ('name', 'kind', 'path', 'module', 'enabled')) for item in items):
                self.items = items
                self.inventory_target = self.blender.text()
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        self.render_installed()
        self.update_installed_controls()
        if self.items:
            self.message.setText('Showing saved installed items. Scan the folder to check for changes made in Blender.')

    def render_installed(self):
        self.installed_table.setRowCount(len(self.items))
        for row, item in enumerate(self.items):
            asset = item['kind'] == 'Asset library'
            detail = ('App-managed files' if item.get('managed') else 'External library; files retained') if asset else item.get('startup_error', '')
            self.put_row(self.installed_table, row, [item['name'], item['kind'], 'Registered' if asset else enablement(item), detail, item['path']])

    def restore_scan(self):
        try:
            data = self.scan_store.load()
            if 'snapshots' in data:
                data = data['snapshots'].get(key(self.blender.text()), {})
            if data.get('blender') != self.blender.text() or data.get('folder') != self.folder.text():
                return False
            rows = data['packages']
            if not isinstance(rows, list):
                return False
            packages = [Package(**row['package']) for row in rows]
            if any(not isinstance(row['status'], str) or not isinstance(row['detail'], str) for row in rows):
                return False
            self.packages = packages
            self.scan_target = (self.blender.text(), self.folder.text())
            self.table.setRowCount(len(rows))
            for index, (package, row) in enumerate(zip(packages, rows)):
                date = self.install_dates.display(self.blender.text(), package, row['status'])
                self.put_row(self.table, index, [package.name, package.kind, row['status'], row['detail'], package.path, date], bool(package.package_id), self.is_installed_status(row['status']))
            self.update_install_control()
            return True
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return False

    def save_scan(self):
        if not self.scan_target:
            return
        rows = [{'package': asdict(package), 'status': self.table.item(row, 3).text(),
                 'detail': self.table.item(row, 4).text()} for row, package in enumerate(self.packages)]
        try:
            data = self.scan_store.load()
            snapshots = data.get('snapshots', {})
            if not isinstance(snapshots, dict):
                snapshots = {}
            if 'blender' in data:
                snapshots[key(data['blender'])] = data
        except (OSError, ValueError, TypeError, AttributeError):
            snapshots = {}
        snapshots[key(self.scan_target[0])] = {'blender': self.scan_target[0], 'folder': self.scan_target[1], 'packages': rows}
        self.scan_store.save({'snapshots': snapshots})

    @staticmethod
    def is_installed_status(status):
        return status in ('Enabled (saved)', 'Enabled (saved); startup error',
                          'Installed, disabled', 'Multiple installations',
                          'Library registered', 'Library folder missing')

    def change_scan_target(self):
        if not self.restore_scan():
            self.scan_target = None
            self.packages = []
            self.table.setRowCount(0)
            self.update_install_control()
            self.message.setText('Scan the folder for the selected Blender version.')

    @staticmethod
    def select_all(table, checked):
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    @staticmethod
    def set_result_text(item, text, is_status=False):
        item.setText(text.splitlines()[0] if text else '')
        item.setToolTip(text)
        failed = text.startswith(('Failed:', 'Status unavailable:', 'Operation reported complete; saved state unverified:'))
        if failed or 'startup error' in text.lower():
            color = QBrush(QColor('#c62828'))
        elif is_status and (Window.is_installed_status(text) or text == 'Registered'):
            color = QBrush(QColor('#218838'))
        else:
            color = QBrush()
        item.setForeground(color)

    @staticmethod
    def put_row(table, row, values, selectable=True, checked=False):
        check = QTableWidgetItem()
        check.setFlags(Qt.ItemFlag.ItemIsEnabled | (Qt.ItemFlag.ItemIsUserCheckable if selectable else Qt.ItemFlag.NoItemFlags))
        check.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        table.setItem(row, 0, check)
        for col, value in enumerate(values, 1):
            item = QTableWidgetItem(str(value))
            item.setToolTip(str(value))
            if col in (3, 4):
                Window.set_result_text(item, str(value), is_status=(col == 3))
            table.setItem(row, col, item)

    def pick_blender(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Select Blender', self.blender.text(), 'Blender executable (blender.exe);;All files (*)')
        if path:
            self.blender.setText(path)
            self.remember_blender(path)

    def pick_folder(self, field):
        path = QFileDialog.getExistingDirectory(self, 'Select folder', field.text())
        if path:
            field.setText(path)

    def warn(self, text):
        QMessageBox.warning(self, 'Check selection', text)

    def start_scan(self):
        if not self.folder.text().strip() or not Path(self.folder.text()).is_dir():
            self.warn('Choose an existing add-on parent folder.')
            return
        self.launch('scan', folder=self.folder.text())

    def start_install(self):
        if self.scan_target != (self.blender.text(), self.folder.text()):
            self.warn('Scan again after changing Blender or the add-on parent folder.')
            return
        selected = [(i, p) for i, p in enumerate(self.packages) if self.checked(self.table, i)]
        if not selected:
            self.warn('Select at least one package.')
            return
        counts = Counter((p.kind, p.package_id) for _, p in selected)
        if any(count > 1 for count in counts.values()):
            self.warn('Select one source per add-on or asset-library identity. Identical asset ZIPs count as one library.')
            return
        if any(p.kind == 'Asset library' for _, p in selected) and not self.destination.text().strip():
            self.warn('Choose a permanent asset destination folder first.')
            return
        self.launch('install', selected=selected, enable=self.enable.isChecked(),
                    replace=self.replace.isChecked(), destination=self.destination.text())

    @staticmethod
    def checked(table, row):
        return table.item(row, 0).checkState() == Qt.CheckState.Checked

    def selected_installed(self):
        if self.inventory_target != self.blender.text():
            self.warn('Scan the folder after changing Blender.')
            return []
        selected = [(i, item) for i, item in enumerate(self.items) if self.checked(self.installed_table, i)]
        if not selected:
            self.warn('Select at least one installed item.')
        return selected

    def start_enable(self):
        selected = self.selected_installed()
        if selected and all(item['kind'] == 'Asset library' for _, item in selected):
            QMessageBox.information(self, 'Asset libraries', 'Registered asset libraries do not need enabling. Select an add-on to enable it.')
            return
        selected = [(i, item) for i, item in selected if item['kind'] != 'Asset library']
        if selected:
            self.launch('enable', selected=selected)

    def start_uninstall(self):
        selected = self.selected_installed()
        if not selected:
            return
        delete = self.delete_files.isChecked()
        dialog = QMessageBox(self)
        dialog.setWindowTitle('Confirm batch uninstall')
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText(f'Uninstall {len(selected)} selected item(s)?')
        lines = []
        for _, item in selected:
            action = 'Remove add-on files'
            if item['kind'] == 'Asset library':
                action = 'Remove library entry; DELETE extracted files' if delete and item.get('managed') else 'Remove library entry; keep files'
            lines.append(item['name'] + ' — ' + action + '\n' + item['path'])
        text = '\n\n'.join(lines)
        dialog.setInformativeText(text if len(text) < 1500 else 'Review the full selection under Show Details. Source ZIPs are retained.')
        dialog.setDetailedText(text)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if dialog.exec() == QMessageBox.StandardButton.Yes:
            self.launch('uninstall', selected=selected, delete_assets=delete)

    def launch(self, action, **kwargs):
        if self.worker and self.worker.isRunning():
            return
        if not Path(self.blender.text()).is_file():
            self.warn('Select an existing Blender executable.')
            return
        self.remember_blender(self.blender.text())
        for name, field in [('blender', self.blender), ('folder', self.folder), ('destination', self.destination)]:
            self.settings.setValue(name, field.text())
        self.operation = action
        self.operation_executable = self.blender.text()
        self.operation_folder = self.folder.text()
        self.operation_selected = kwargs.get('selected', [])
        self.pending, self.error = None, None
        self.operation_results = {}
        self.inputs.setEnabled(False)
        self.tabs.setEnabled(False)
        self.worker = Worker(action, self.blender.text(), self.store, install_dates=self.install_dates, **kwargs)
        self.worker.completed.connect(self.receive)
        self.worker.failed.connect(self.receive_error)
        self.worker.progress.connect(self.show_progress)
        self.worker.result.connect(self.show_result)
        self.worker.warning.connect(self.log.appendPlainText)
        self.worker.finished.connect(self.worker_finished)
        self.worker.start()

    def receive(self, result):
        self.pending = result

    def receive_error(self, error):
        self.error = error

    def show_progress(self, current, total, text):
        self.bar.setRange(0, total)
        self.bar.setValue(current)
        self.message.setText(text)

    def show_result(self, row, text):
        self.operation_results[row] = text
        table = self.table if self.operation == 'install' else self.installed_table
        self.set_result_text(table.item(row, 4), text)
        name = next((p.name if self.operation == 'install' else p['name'] for i, p in self.operation_selected if i == row), '')
        self.log.appendPlainText(name + ': ' + text + '\n')

    def worker_finished(self):
        self.inputs.setEnabled(True)
        self.tabs.setEnabled(True)
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        if self.error:
            self.message.setText('Operation failed; see details below.')
            self.log.appendPlainText(self.error)
            QMessageBox.critical(self, 'Operation failed', self.error)
            return
        if not self.pending:
            return
        inv = self.pending['inventory']
        self.inventory_target = self.operation_executable
        if 'packages' in self.pending:
            self.packages = self.pending['packages']
            self.scan_target = (self.operation_executable, self.operation_folder)
            counts = Counter((p.kind, p.package_id) for p in self.packages if p.package_id)
            self.table.setRowCount(len(self.packages))
            for row, package in enumerate(self.packages):
                status = status_for(package, inv, self.store)
                duplicate = counts[(package.kind, package.package_id)] > 1
                detail = package.detail + ('; duplicate identity — select only one' if duplicate else '')
                date = self.install_dates.display(self.operation_executable, package, status)
                self.put_row(self.table, row, [package.name, package.kind, status, detail, package.path, date], bool(package.package_id), self.is_installed_status(status))
        elif self.scan_target and self.scan_target[0] == self.operation_executable:
            for row, package in enumerate(self.packages):
                status = status_for(package, inv, self.store)
                self.set_result_text(self.table.item(row, 3), status, is_status=True)
                self.table.item(row, 6).setText(self.install_dates.display(self.operation_executable, package, status))
                self.table.item(row, 0).setCheckState(Qt.CheckState.Checked if self.is_installed_status(status) else Qt.CheckState.Unchecked)
        self.items = installed_items(inv, self.store)
        self.render_installed()
        if self.operation in ('enable', 'uninstall'):
            for row, original in self.operation_selected:
                result = self.operation_results.get(row)
                if result:
                    for index, item in enumerate(self.items):
                        if (item['kind'], item['module'], key(item['path'])) == (original['kind'], original['module'], key(original['path'])):
                            self.set_result_text(self.installed_table.item(index, 4), result)
                            break
        try:
            try:
                cached = self.inventory_store.load()
                if not isinstance(cached, dict):
                    cached = {}
            except (OSError, ValueError):
                cached = {}
            cached[key(self.operation_executable)] = self.items
            self.inventory_store.save(cached)
        except OSError as exc:
            self.log.appendPlainText('Could not save installed items: ' + str(exc))
        try:
            self.save_scan()
        except OSError as exc:
            self.log.appendPlainText('Could not save scanned items: ' + str(exc))
        self.update_installed_controls()
        self.update_install_control()
        self.message.setText(f'Blender {inv["version"]}: {len(self.items)} user-installed item(s). Results remain in the log below.')

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            event.ignore()
            self.message.setText('Please wait for the current operation to finish.')
        else:
            event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName('BlenderBatchInstaller')
    app.setOrganizationName('BlenderBatchInstaller')
    window = Window()
    window.show()
    sys.exit(app.exec())

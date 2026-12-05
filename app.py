"""PySide6 desktop interface. Launch with main.py."""
import sys
import os
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QStyle, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget)

from backend import InstallDates, LibraryStore, installed_items, status_for, key
from worker import Worker
from scanner import Package


class BlenderComboBox(QComboBox):
    about_to_show = Signal()

    def showPopup(self):
        self.about_to_show.emit()
        super().showPopup()


class SelectionTable(QTableWidget):
    """Paint one selection state down the checkbox column with the mouse."""
    def __init__(self, *args):
        super().__init__(*args)
        self.drag_check_state = None
        self.drag_row = None

    def set_row_checked(self, row, state):
        item = self.item(row, 0)
        if item and item.flags() & Qt.ItemFlag.ItemIsEnabled and item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            item.setCheckState(state)

    def mousePressEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        item = self.item(index.row(), 0) if index.isValid() and index.column() == 0 else None
        if (event.button() == Qt.MouseButton.LeftButton and item
                and item.flags() & Qt.ItemFlag.ItemIsEnabled
                and item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            self.drag_check_state = (Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked
                                     else Qt.CheckState.Checked)
            self.drag_row = index.row()
            self.set_row_checked(self.drag_row, self.drag_check_state)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag_check_state is not None:
            index = self.indexAt(event.position().toPoint())
            if index.isValid() and index.column() == 0:
                row = index.row()
                for current in range(min(self.drag_row, row), max(self.drag_row, row) + 1):
                    self.set_row_checked(current, self.drag_check_state)
                self.drag_row = row
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.drag_check_state is not None:
            self.drag_check_state = None
            self.drag_row = None
            event.accept()
            return
        super().mouseReleaseEvent(event)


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
        self.blender_choices = BlenderComboBox()
        self.blender_choices.setEditable(True)
        self.blender_choices.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        saved = self.settings.value('blender', '', type=str)
        history = self.settings.value('blender_executables', [], type=list)
        for path in [saved, *history, *self.find_blenders()]:
            self.add_blender_choice(path)
        self.blender_choices.setCurrentText(saved if saved and Path(saved).is_file() else self.default_blender())
        self.persist_blender_choices()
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
        self.path_row(install_layout, 'Add-on and asset library folder', self.folder, lambda: self.pick_folder(self.folder))
        self.scan = QPushButton('Scan folder')
        self.scan.clicked.connect(self.start_scan)
        install_layout.addWidget(self.scan, alignment=Qt.AlignmentFlag.AlignLeft)
        self.table = self.make_table(['Select', 'Name', 'Type', 'Status', 'Last result', 'Source', 'Installed date'])
        self.table.setColumnWidth(6, 140)
        install_layout.addWidget(self.table)
        controls = QHBoxLayout()
        self.selection_buttons(controls, self.table)
        self.enable = QCheckBox('Enable after installation')
        self.enable.setChecked(True)
        self.replace = QCheckBox('Replace existing add-ons')
        self.replace.setToolTip('Install the selected version even if an add-on with the same ID is already installed. Also re-extract matching asset libraries.')
        controls.addWidget(self.enable)
        controls.addWidget(self.replace)
        self.install = QPushButton('Install selected')
        self.install.setMaximumWidth(130)
        self.install.clicked.connect(self.start_install)
        self.table.itemChanged.connect(self.update_install_control)
        self.delete_files = QCheckBox('Also delete selected app-managed asset folders')
        self.delete_files.setToolTip('Delete extracted asset-library folders when uninstalling. The original ZIPs are kept. Leave unchecked to keep the extracted files for faster reinstallation.')
        controls.addWidget(self.delete_files)
        controls.addWidget(self.install)
        self.uninstall = QPushButton('Uninstall selected')
        self.uninstall.clicked.connect(self.start_uninstall)
        self.update_install_control()
        controls.addWidget(self.uninstall)
        self.cancel_uninstall = QPushButton('Cancel uninstall')
        self.cancel_uninstall.setEnabled(False)
        self.cancel_uninstall.clicked.connect(self.request_cancel_operation)
        controls.addWidget(self.cancel_uninstall)
        controls.addStretch()
        install_layout.addLayout(controls)
        install_layout.addWidget(QLabel('Asset files must contain marked assets to appear in Blender’s Asset Browser.'))
        self.tabs.addTab(install_page, 'Install from folder')
        tab_height = self.tabs.tabBar().sizeHint().height()
        overlap = self.style().pixelMetric(QStyle.PixelMetric.PM_TabBarBaseOverlap, None, self.tabs)
        log_layout.setContentsMargins(0, max(0, tab_height - overlap), 0, 0)
        self.blender_choices.about_to_show.connect(self.prune_blender_choices)
        self.blender.textChanged.connect(self.restore_inventory)
        self.blender.textChanged.connect(self.change_scan_target)
        layout.addWidget(QLabel('Close Blender before changing add-ons or libraries. Preferences are backed up before each batch.'))
        self.message = QLabel('Choose Blender and an add-on and asset library folder, then scan it.')
        layout.addWidget(self.message)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1)
        layout.addWidget(self.bar)
        self.restore_inventory()
        restored = self.restore_scan()
        if Path(self.blender.text()).is_file():
            if restored:
                QTimer.singleShot(0, self.start_recovery_refresh)
            elif self.folder.text().strip() and Path(self.folder.text()).is_dir():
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
        if path and Path(path).is_file() and not any(os.path.normcase(os.path.normpath(self.blender_choices.itemText(i))) ==
                            os.path.normcase(os.path.normpath(path)) for i in range(self.blender_choices.count())):
            self.blender_choices.addItem(path)

    def persist_blender_choices(self):
        self.settings.setValue('blender', self.blender_choices.currentText())
        self.settings.setValue('blender_executables', [self.blender_choices.itemText(i)
                                                       for i in range(self.blender_choices.count())])

    def prune_blender_choices(self):
        current = self.blender_choices.currentText()
        for index in reversed(range(self.blender_choices.count())):
            if not Path(self.blender_choices.itemText(index)).is_file():
                self.blender_choices.removeItem(index)
        if current and Path(current).is_file():
            self.blender_choices.setCurrentText(current)
        elif current:
            self.blender_choices.setCurrentIndex(0 if self.blender_choices.count() else -1)
            if not self.blender_choices.count():
                self.blender_choices.clearEditText()
        self.persist_blender_choices()

    def remember_blender(self, path):
        self.add_blender_choice(path)
        self.persist_blender_choices()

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
        table = SelectionTable(0, len(headers))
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

    def update_install_control(self, *_):
        worker = getattr(self, 'worker', None)
        idle = not (worker and worker.isRunning())
        selected = [row for row in range(self.table.rowCount())
                    if self.table.item(row, 0) is not None and self.checked(self.table, row)]
        self.install.setEnabled(idle and bool(selected))
        self.uninstall.setEnabled(idle and any(
            self.table.item(row, 3) is not None
            and Window.raw_scan_status(self.table.item(row, 3).text()) in
                ('Enabled (saved)', 'Enabled (saved); startup error', 'Installed, disabled',
                 'Multiple installations', 'Library registered')
            for row in selected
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
            if any(not isinstance(row['status'], str) or not isinstance(row.get('last_result', ''), str) for row in rows):
                return False
            self.packages = packages
            self.scan_target = (self.blender.text(), self.folder.text())
            self.table.setRowCount(len(rows))
            counts = Counter((p.kind, p.package_id) for p in packages if p.package_id)
            for index, (package, row) in enumerate(zip(packages, rows)):
                status = self.raw_scan_status(row['status'])
                date = self.install_dates.display(self.blender.text(), package, status)
                result = row.get('last_result', '')
                if result in ('Installing…', 'Uninstalling…'):
                    result = 'Interrupted: operation outcome unknown; check Blender status.'
                self.put_row(self.table, index, [package.name, package.kind, self.scan_status(package, status), result, package.path, date], bool(package.package_id), self.is_installed_status(status))
                self.set_package_tooltip(index, package, counts)
            self.update_install_control()
            return True
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return False

    def save_scan(self):
        if not self.scan_target:
            return
        rows = [{'package': asdict(package), 'status': self.raw_scan_status(self.table.item(row, 3).text()),
                 'last_result': self.table.item(row, 4).toolTip()} for row, package in enumerate(self.packages)]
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
    def scan_status(package, status):
        if package.kind in ('Legacy', 'Extension'):
            labels = {'Enabled (saved)': 'Same add-on installed; enabled',
                      'Enabled (saved); startup error': 'Same add-on installed; startup error',
                      'Installed, disabled': 'Same add-on installed; disabled',
                      'Multiple installations': 'Same add-on installed in multiple repositories'}
            return labels.get(status, status)
        return status

    @staticmethod
    def raw_scan_status(status):
        labels = {'Same add-on installed; enabled': 'Enabled (saved)',
                  'Same add-on installed; startup error': 'Enabled (saved); startup error',
                  'Same add-on installed; disabled': 'Installed, disabled',
                  'Same add-on installed in multiple repositories': 'Multiple installations'}
        return labels.get(status, status)

    @staticmethod
    def is_installed_status(status):
        status = Window.raw_scan_status(status)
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
        elif is_status and Window.raw_scan_status(text) in ('Installed, disabled', 'Multiple installations', 'Library folder missing'):
            color = QBrush(QColor('#b36b00'))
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

    def set_package_tooltip(self, row, package, counts):
        detail = package.detail
        if package.package_id and counts[(package.kind, package.package_id)] > 1:
            detail += '; duplicate identity — select only one'
        self.table.item(row, 1).setToolTip(detail or package.name)
        self.table.item(row, 2).setToolTip(detail or package.kind)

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
            self.warn('Choose an existing add-on and asset library folder.')
            return
        self.launch('scan', folder=self.folder.text())

    def start_recovery_refresh(self):
        self.launch('refresh', recovery=True)

    def start_install(self):
        if self.scan_target != (self.blender.text(), self.folder.text()):
            self.warn('Scan again after changing Blender or the add-on and asset library folder.')
            return
        selected = [(i, p) for i, p in enumerate(self.packages) if self.checked(self.table, i)]
        if not selected:
            self.warn('Select at least one package.')
            return
        counts = Counter((p.kind, p.package_id) for _, p in selected)
        if any(count > 1 for count in counts.values()):
            self.warn('Select one source per add-on or asset-library identity. Identical asset ZIPs count as one library.')
            return
        self.launch('install', selected=selected, enable=self.enable.isChecked(),
                    replace=self.replace.isChecked(), destination=self.folder.text())

    @staticmethod
    def checked(table, row):
        return table.item(row, 0).checkState() == Qt.CheckState.Checked

    def selected_installed(self):
        if self.scan_target != (self.blender.text(), self.folder.text()) or self.inventory_target != self.blender.text():
            self.warn('Scan the folder after changing Blender or the add-on and asset library folder.')
            return []
        selected, seen = [], set()
        for row, package in enumerate(self.packages):
            if not self.checked(self.table, row):
                continue
            record = self.store.find(package.package_id) if package.kind == 'Asset library' else None
            for item in self.items:
                matches = (item['kind'] == package.kind and (
                    (package.kind == 'Legacy' and item['module'] == package.package_id) or
                    (package.kind == 'Extension' and item['module'].rsplit('.', 1)[-1] == package.package_id) or
                    (package.kind == 'Asset library' and record and key(item['path']) == key(record['path']))))
                identity = (item['kind'], item['module'], key(item['path']))
                if matches and identity not in seen:
                    selected.append((row, item))
                    seen.add(identity)
        if not selected:
            self.warn('Select at least one installed package in the folder table.')
        return selected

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
        for name, field in [('blender', self.blender), ('folder', self.folder)]:
            self.settings.setValue(name, field.text())
        self.recovery_refresh = kwargs.pop('recovery', False)
        self.operation = action
        self.operation_executable = self.blender.text()
        self.operation_folder = self.folder.text()
        self.operation_selected = kwargs.get('selected', [])
        self.pending, self.error = None, None
        self.operation_results = {}
        self.inputs.setEnabled(False)
        self.busy_controls = [(widget, widget.isEnabled()) for widget in self.tabs.findChildren(QWidget)
                              if isinstance(widget, (QPushButton, QLineEdit, QTableWidget, QCheckBox))
                              and widget is not self.cancel_uninstall]
        for widget, _ in self.busy_controls:
            widget.setEnabled(False)
        self.worker = Worker(action, self.blender.text(), self.store, install_dates=self.install_dates, **kwargs)
        self.worker.persist_start = action in ('install', 'uninstall')
        self.worker.completed.connect(self.receive)
        self.worker.failed.connect(self.receive_error)
        self.worker.progress.connect(self.show_progress)
        self.worker.result.connect(self.show_result)
        self.worker.item_started.connect(self.show_item_started)
        self.worker.inventory_updated.connect(self.update_live_inventory)
        self.worker.warning.connect(self.log.appendPlainText)
        self.worker.finished.connect(self.worker_finished)
        self.cancel_uninstall.setText('Cancel install' if action == 'install' else 'Cancel uninstall')
        self.cancel_uninstall.setEnabled(action in ('install', 'uninstall'))
        self.worker.start()

    def request_cancel_operation(self):
        if self.worker and self.worker.isRunning() and self.operation in ('install', 'uninstall'):
            self.worker.requestInterruption()
            self.cancel_uninstall.setEnabled(False)
            self.message.setText(f'Cancelling {self.operation} after the current item finishes…')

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
        table = self.table
        self.set_result_text(table.item(row, 4), text)
        name = next((p.name if self.operation == 'install' else p['name'] for i, p in self.operation_selected if i == row), '')
        self.log.appendPlainText(name + ': ' + text + '\n')
        self.save_scan_safely()

    def show_item_started(self, row, action):
        try:
            self.set_result_text(self.table.item(row, 4),
                                 'Installing…' if action == 'install' else 'Uninstalling…')
            self.save_scan_safely()
        finally:
            self.worker.start_persisted.set()

    def update_live_inventory(self, inv):
        self.inventory_target = self.operation_executable
        self.items = installed_items(inv, self.store)
        self.save_inventory()
        if self.scan_target != (self.operation_executable, self.operation_folder):
            return
        for row, package in enumerate(self.packages):
            status = status_for(package, inv, self.store)
            self.set_result_text(self.table.item(row, 3), Window.scan_status(package, status), is_status=True)
            self.table.item(row, 6).setText(self.install_dates.display(self.operation_executable, package, status))
            self.table.item(row, 0).setCheckState(Qt.CheckState.Checked if self.is_installed_status(status) else Qt.CheckState.Unchecked)
        self.save_scan_safely()

    def save_scan_safely(self):
        try:
            self.save_scan()
        except (OSError, ValueError, TypeError) as exc:
            self.log.appendPlainText('Could not save scanned items: ' + str(exc))

    def save_inventory(self):
        try:
            try:
                cached = self.inventory_store.load()
                if not isinstance(cached, dict):
                    cached = {}
            except (OSError, ValueError):
                cached = {}
            cached[key(self.operation_executable)] = self.items
            self.inventory_store.save(cached)
        except (OSError, ValueError, TypeError) as exc:
            self.log.appendPlainText('Could not save installed items: ' + str(exc))

    def worker_finished(self):
        self.inputs.setEnabled(True)
        for widget, enabled in self.busy_controls:
            widget.setEnabled(enabled)
        self.cancel_uninstall.setEnabled(False)
        self.update_install_control()
        self.bar.setRange(0, 1)
        self.bar.setValue(1)
        if self.error:
            if self.inventory_target == self.operation_executable:
                self.save_inventory()
            try:
                self.save_scan()
            except OSError as exc:
                self.log.appendPlainText('Could not save scanned items: ' + str(exc))
            if self.recovery_refresh:
                self.message.setText('Saved state shown; Blender status could not be verified.')
                self.log.appendPlainText('Could not refresh Blender status: ' + self.error)
                return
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
                date = self.install_dates.display(self.operation_executable, package, status)
                self.put_row(self.table, row, [package.name, package.kind, Window.scan_status(package, status), '', package.path, date], bool(package.package_id), self.is_installed_status(status))
                self.set_package_tooltip(row, package, counts)
        elif self.scan_target and self.scan_target[0] == self.operation_executable:
            for row, package in enumerate(self.packages):
                status = status_for(package, inv, self.store)
                self.set_result_text(self.table.item(row, 3), Window.scan_status(package, status), is_status=True)
                self.table.item(row, 6).setText(self.install_dates.display(self.operation_executable, package, status))
                self.table.item(row, 0).setCheckState(Qt.CheckState.Checked if self.is_installed_status(status) else Qt.CheckState.Unchecked)
        self.items = installed_items(inv, self.store)
        self.save_inventory()
        try:
            self.save_scan()
        except OSError as exc:
            self.log.appendPlainText('Could not save scanned items: ' + str(exc))
        self.update_install_control()
        if self.pending.get('cancelled'):
            self.message.setText(f'{self.operation.title()} cancelled. Completed changes remain in place; see the results log.')
            self.log.appendPlainText(f'{self.operation.title()} cancelled. Completed changes remain in place.')
        else:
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

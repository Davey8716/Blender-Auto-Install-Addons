from pathlib import Path
import tempfile
import zipfile
import os
import threading

from PySide6.QtCore import QThread, Signal

from backend import (BlenderResultUnknown, BlenderShutdownCrash, blender_call, process, require_closed,
                     status_for, key, installed_items)
from scanner import scan_folder


class StatusUnavailable(RuntimeError):
    pass


def standalone_addon_archive(path, module, destination):
    """Stage a single-file add-on without a conflicting top-level license file."""
    with zipfile.ZipFile(path) as source:
        files = [info for info in source.infolist() if not info.is_dir()]
        addon = module + '.py'
        licenses = {'license', 'license.txt', 'license.md', 'licence', 'licence.txt', 'licence.md'}
        if not any(info.filename == addon for info in files):
            return False
        if not any(info.filename.lower() in licenses for info in files):
            return False
        if any(info.filename != addon and info.filename.lower() not in licenses for info in files):
            return False
        with zipfile.ZipFile(destination, 'w') as staged:
            staged.writestr(addon, source.read(addon))
    return True


def stage_addon_folder(source, destination):
    """Package an unpacked add-on with its top-level module directory intact."""
    source = Path(source)
    with zipfile.ZipFile(destination, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for root, directories, files in os.walk(source, followlinks=False):
            directories.sort()
            for name in directories + files:
                if (Path(root) / name).is_symlink():
                    raise RuntimeError('Add-on folders containing symbolic links cannot be installed')
            for name in sorted(files):
                path = Path(root) / name
                archive.write(path, str(Path(source.name) / path.relative_to(source)))


class Worker(QThread):
    completed = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int, str)
    result = Signal(int, str)
    item_started = Signal(int, str)
    inventory_updated = Signal(object)
    warning = Signal(str)

    def __init__(self, action, executable, store, folder='', selected=(), enable=True,
                 replace=False, destination='', delete_assets=False, install_dates=None):
        super().__init__()
        self.action, self.executable, self.store = action, executable, store
        self.folder, self.selected = folder, selected
        self.enable, self.replace = enable, replace
        self.destination, self.delete_assets = destination, delete_assets
        self.warnings = []
        self.operation_completed = False
        self.install_dates = install_dates
        self.persist_start = False
        self.start_persisted = threading.Event()

    def record_install(self, package, path):
        if self.install_dates:
            try:
                self.install_dates.record(self.executable, package, path)
            except (OSError, ValueError, TypeError) as exc:
                self.warnings.append('Could not save installation date: ' + str(exc))

    def forget_install(self, path):
        if self.install_dates:
            try:
                self.install_dates.remove(self.executable, path)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self.warnings.append('Could not remove installation date: ' + str(exc))

    def mutate(self, op, **values):
        try:
            result = blender_call(self.executable, op, **values)
        except BlenderShutdownCrash as exc:
            crashed = (exc.code & 0xffffffff) in (0xc0000005, 0xc0000409) or 'EXCEPTION_' in exc.output
            condition = 'crashed during shutdown' if crashed else 'exited abnormally after reporting completion'
            self.warnings.append('Operation reported complete; Blender ' + condition + '. ' + str(exc))
            result = exc.data
        except BlenderResultUnknown as exc:
            raise StatusUnavailable('Operation status is unknown; check Blender before retrying. ' + str(exc)) from exc
        self.operation_completed = True
        return result

    def inventory(self):
        def read_inventory(gui=False):
            try:
                return blender_call(self.executable, 'inventory', **({'gui': True} if gui else {}))
            except BlenderShutdownCrash as exc:
                # Inventory is read-only and the helper writes its complete reply
                # before quitting. Preserve it even if an add-on crashes on exit.
                self.warning.emit('Inventory completed, but Blender exited abnormally during shutdown: ' + str(exc))
                return exc.data

        try:
            inv = read_inventory()
            entries = list(inv['modules'].values()) + [info for repo in inv['repos'] for info in repo['packages'].values()]
            if any(item.get('enabled') and item.get('startup_error') for item in entries):
                raise RuntimeError('A saved add-on could not load in background mode')
            return inv
        except Exception as background_error:
            try:
                return read_inventory(gui=True)
            except Exception as gui_error:
                raise StatusUnavailable('Could not verify Blender status in background or with the interface.\n'
                                        f'Background: {background_error}\nInterface: {gui_error}') from gui_error

    def with_warnings(self, message):
        return message + ('\n' + '\n'.join(self.warnings) if self.warnings else '')

    def run(self):
        try:
            self.progress.emit(0, 0, 'Reading Blender configuration…')
            if self.action not in ('scan', 'refresh'):
                require_closed(self.executable)
                try:
                    blender_call(self.executable, 'backup')
                except BlenderShutdownCrash as exc:
                    self.warning.emit('Backup completed, but Blender exited abnormally during shutdown: ' + str(exc))
            inv = self.inventory()
            if self.action == 'scan':
                packages = scan_folder(self.folder)
                self.completed.emit({'inventory': inv, 'packages': packages})
                return
            if self.action == 'refresh':
                self.completed.emit({'inventory': inv})
                return
            for number, (row, item) in enumerate(self.selected, 1):
                if self.action in ('install', 'uninstall') and self.isInterruptionRequested():
                    self.completed.emit({'inventory': inv, 'cancelled': True})
                    return
                name = item.name if self.action == 'install' else item['name']
                self.progress.emit(number - 1, len(self.selected), self.action.title() + ': ' + name)
                self.start_persisted.clear()
                self.item_started.emit(row, self.action)
                if self.persist_start:
                    self.start_persisted.wait()
                self.warnings = []
                self.operation_completed = False
                try:
                    if self.action in ('enable', 'uninstall'):
                        current = next((entry for entry in installed_items(inv, self.store)
                                        if entry['kind'] == item['kind'] and entry['module'] == item['module']
                                        and key(entry['path']) == key(item['path'])), None)
                        if current is None:
                            raise RuntimeError('Item no longer matches Blender inventory; refresh the list')
                        item = current
                    if self.action == 'install':
                        message = self.install(item, inv)
                    elif self.action == 'enable':
                        self.mutate('enable', gui=True, module=item['module'])
                        self.verify_enabled(item['module'])
                        message = 'Enabled and preferences saved'
                    else:
                        message = self.uninstall(item)
                    self.result.emit(row, self.with_warnings(message))
                except StatusUnavailable as exc:
                    prefix = 'Operation reported complete; saved state unverified: ' if self.operation_completed else 'Status unavailable: '
                    self.result.emit(row, self.with_warnings(prefix + str(exc)))
                except Exception as exc:
                    self.result.emit(row, self.with_warnings('Failed: ' + str(exc)))
                try:
                    inv = self.inventory()
                except Exception as exc:
                    self.result.emit(row, 'Status unavailable: Could not verify Blender state after this operation. ' + str(exc))
                    raise RuntimeError('Cannot refresh Blender status; batch stopped: ' + str(exc)) from exc
                self.inventory_updated.emit(inv)
            self.progress.emit(len(self.selected), len(self.selected), 'Batch complete; see per-item results.')
            self.completed.emit({'inventory': inv})
        except Exception as exc:
            self.failed.emit(str(exc))

    def verify_enabled(self, module):
        inv = self.inventory()
        if module.startswith('bl_ext.'):
            _, repo, ident = module.split('.', 2)
            info = next(r for r in inv['repos'] if r['id'] == repo)['packages'].get(ident)
        else:
            info = inv['modules'].get(module)
        if not info or not info['enabled']:
            raise RuntimeError('Preference-saving failure: enablement was not persisted')
        # Background inventory can fail to register UI-dependent add-ons even when saved correctly.

    def install(self, package, inv):
        if package.kind == 'Asset library':
            path, extracted = self.store.extract(package, self.destination, self.replace)
            try:
                self.mutate('library-add', gui=True, path=path, name=Path(package.path).stem)
                updated = self.inventory()
                if not any(key(lib['path']) == key(path) for lib in updated['libraries']):
                    raise RuntimeError('Library registration was not saved')
                if extracted:
                    self.record_install(package, path)
            except StatusUnavailable:
                raise
            except Exception as exc:
                raise RuntimeError('Files extracted at ' + path + '; library registration failed: ' + str(exc)) from exc
            return 'Extracted and registered' if extracted else 'Existing files registered; extraction skipped'
        current = status_for(package, inv, self.store)
        if current == 'Multiple installations':
            raise RuntimeError('Installed in multiple repositories; manage each in Installed items')
        install = current == 'Not installed' or self.replace
        if not install and self.enable and current == 'Enabled (saved)':
            return 'Already enabled; installation skipped'
        if package.kind == 'Legacy':
            module = package.package_id
            if install:
                with tempfile.TemporaryDirectory(prefix='blender-addon-') as directory:
                    staged = str(Path(directory) / 'addon.zip')
                    source = Path(package.path)
                    if source.is_dir():
                        stage_addon_folder(source, staged)
                        path = staged
                    elif source.suffix.lower() == '.py':
                        path = package.path
                    else:
                        path = staged if standalone_addon_archive(package.path, module, staged) else package.path
                    self.mutate('legacy-install', path=path, module=module, replace=self.replace)
                info = self.inventory()['modules'].get(module)
                if not info:
                    raise StatusUnavailable('Installation completion was reported, but the add-on was not found on recheck.')
                self.record_install(package, info['path'])
        elif package.kind == 'Extension':
            existing = [r for r in inv['repos'] if package.package_id in r['packages']]
            choices = [r for r in inv['repos'] if r['source'] == 'USER' and r['enabled']]
            repo = existing[0] if existing else next((r for r in choices if r['id'] == 'user_default'), choices[0] if choices else None)
            if not repo or repo not in choices:
                raise RuntimeError('No enabled user extension repository available')
            module = 'bl_ext.' + repo['id'] + '.' + package.package_id
            if install:
                code, out, err = process([self.executable, '--command', 'extension', 'install-file', '-r', repo['id'], package.path])
                if code:
                    raise RuntimeError('Installation failed: ' + (out + err)[-4000:])
                self.operation_completed = True
                updated = self.inventory()
                if status_for(package, updated, self.store) == 'Not installed':
                    raise RuntimeError('Installation failed: package was not found after command completed. ' + (out + err)[-4000:])
                info = next(r for r in updated['repos'] if r['id'] == repo['id'])['packages'].get(package.package_id)
                if info:
                    self.record_install(package, info['path'])
        else:
            raise RuntimeError('Unsupported archive')
        if self.enable:
            try:
                self.mutate('enable', gui=True, module=module)
                self.verify_enabled(module)
            except StatusUnavailable:
                raise
            except Exception as exc:
                message = str(exc)
                if module == 'MACHIN3tools' and "No module named 'bpy_types'" in message:
                    message += '\nThis MACHIN3tools version is incompatible with this Blender version; install a compatible release.'
                raise RuntimeError('Installed, but enabling failed: ' + message) from exc
            return 'Installed and enabled' if install else 'Enabled existing add-on; installation skipped'
        return 'Installed (enablement unchanged)' if install else 'Skipped: already installed'

    def uninstall(self, item):
        if item['kind'] == 'Asset library':
            # Validate deletion before removing the preference entry.
            delete = self.delete_assets and item.get('managed', False)
            if delete:
                record = self.store.managed(item['path'])
                if not record:
                    raise RuntimeError('Library is no longer app-managed')
                self.store.validate(record)
            self.mutate('library-remove', gui=True, path=item['path'])
            inv = self.inventory()
            if any(key(lib['path']) == key(item['path']) for lib in inv['libraries']):
                raise RuntimeError('Library removal was not saved')
            self.forget_install(item['path'])
            if delete:
                self.store.delete(item['path'])
            return 'Library removed; files deleted' if delete else 'Library removed; files retained'
        self.mutate('remove', gui=True, module=item['module'])
        inv = self.inventory()
        if any(x.get('module') == item['module'] for x in installed_items(inv, self.store)):
            raise RuntimeError('Uninstall incomplete: item still appears in Blender')
        self.forget_install(item['path'])
        return 'Uninstalled'

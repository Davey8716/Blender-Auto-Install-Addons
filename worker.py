from pathlib import Path

from PySide6.QtCore import QThread, Signal

from backend import blender_call, process, require_closed, status_for, key, installed_items
from scanner import scan_folder


class Worker(QThread):
    completed = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int, str)
    result = Signal(int, str)

    def __init__(self, action, executable, store, folder='', selected=(), enable=True,
                 replace=False, destination='', delete_assets=False):
        super().__init__()
        self.action, self.executable, self.store = action, executable, store
        self.folder, self.selected = folder, selected
        self.enable, self.replace = enable, replace
        self.destination, self.delete_assets = destination, delete_assets

    def run(self):
        try:
            self.progress.emit(0, 0, 'Reading Blender configuration…')
            if self.action not in ('scan', 'refresh'):
                require_closed(self.executable)
                blender_call(self.executable, 'backup')
            inv = blender_call(self.executable, 'inventory')
            if self.action == 'scan':
                packages = scan_folder(self.folder)
                self.completed.emit({'inventory': inv, 'packages': packages})
                return
            if self.action == 'refresh':
                self.completed.emit({'inventory': inv})
                return
            for number, (row, item) in enumerate(self.selected, 1):
                name = item.name if self.action == 'install' else item['name']
                self.progress.emit(number - 1, len(self.selected), self.action.title() + ': ' + name)
                try:
                    if self.action == 'install':
                        message = self.install(item, inv)
                    elif self.action == 'enable':
                        blender_call(self.executable, 'enable', gui=True, module=item['module'])
                        self.verify_enabled(item['module'])
                        message = 'Enabled and preferences saved'
                    else:
                        message = self.uninstall(item)
                    self.result.emit(row, message)
                except Exception as exc:
                    self.result.emit(row, 'Failed: ' + str(exc))
                try:
                    inv = blender_call(self.executable, 'inventory')
                except Exception as exc:
                    raise RuntimeError('Cannot refresh Blender status; batch stopped: ' + str(exc)) from exc
            self.progress.emit(len(self.selected), len(self.selected), 'Batch complete; see per-item results.')
            self.completed.emit({'inventory': inv})
        except Exception as exc:
            self.failed.emit(str(exc))

    def verify_enabled(self, module):
        inv = blender_call(self.executable, 'inventory')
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
                blender_call(self.executable, 'library-add', gui=True, path=path, name=Path(package.path).stem)
                updated = blender_call(self.executable, 'inventory')
                if not any(key(lib['path']) == key(path) for lib in updated['libraries']):
                    raise RuntimeError('Library registration was not saved')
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
                blender_call(self.executable, 'legacy-install', path=package.path, module=module, replace=self.replace)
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
                updated = blender_call(self.executable, 'inventory')
                if status_for(package, updated, self.store) == 'Not installed':
                    raise RuntimeError('Installation failed: package was not found after command completed. ' + (out + err)[-4000:])
        else:
            raise RuntimeError('Unsupported archive')
        if self.enable:
            try:
                blender_call(self.executable, 'enable', gui=True, module=module)
                self.verify_enabled(module)
            except Exception as exc:
                raise RuntimeError('Installed, but enabling failed: ' + str(exc)) from exc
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
            blender_call(self.executable, 'library-remove', gui=True, path=item['path'])
            inv = blender_call(self.executable, 'inventory')
            if any(key(lib['path']) == key(item['path']) for lib in inv['libraries']):
                raise RuntimeError('Library removal was not saved')
            if delete:
                self.store.delete(item['path'])
            return 'Library removed; files deleted' if delete else 'Library removed; files retained'
        blender_call(self.executable, 'remove', gui=True, module=item['module'])
        inv = blender_call(self.executable, 'inventory')
        if any(x.get('module') == item['module'] for x in installed_items(inv, self.store)):
            raise RuntimeError('Uninstall incomplete: item still appears in Blender')
        return 'Uninstalled'

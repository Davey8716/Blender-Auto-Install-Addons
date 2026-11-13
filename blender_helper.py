"""Private JSON protocol, executed by the selected Blender executable."""
import json
from pathlib import Path
import shutil
import sys
import traceback
from datetime import datetime

import bpy
import addon_utils


def inside(path, parent):
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def state(module):
    saved = module in bpy.context.preferences.addons
    loaded = bool(addon_utils.check(module)[1])
    return {'enabled': saved, 'loaded': loaded,
            'startup_error': 'Saved as enabled, but registration failed in this process (background mode may require the interface)' if saved and not loaded else ''}


def inventory():
    modules = {}
    system = bpy.utils.system_resource('SCRIPTS')
    for module in addon_utils.modules(refresh=True):
        name = module.__name__
        if name.startswith('bl_ext.'):
            continue
        path = Path(module.__file__).resolve()
        path = path.parent if path.name == '__init__.py' else path
        removable = not inside(path, system) and any(inside(path, directory) for directory in addon_utils.paths())
        modules[name] = dict(state(name), name=module.bl_info.get('name', name), path=str(path), removable=removable)
    repos = []
    extensions = getattr(bpy.context.preferences, 'extensions', None)
    if extensions:
        for index, repo in enumerate(extensions.repos):
            directory = Path(bpy.path.abspath(repo.directory))
            item = {'id': repo.module, 'directory': str(directory), 'source': repo.source,
                    'enabled': repo.enabled, 'index': index, 'packages': {}}
            if directory.is_dir():
                for entry in directory.iterdir():
                    manifest = entry / 'blender_manifest.toml'
                    if not manifest.is_file():
                        continue
                    import tomllib
                    try:
                        metadata = tomllib.loads(manifest.read_text(encoding='utf-8'))
                    except Exception:
                        metadata = {}
                    if metadata.get('type', 'add-on') != 'add-on':
                        continue
                    module = 'bl_ext.' + repo.module + '.' + entry.name
                    item['packages'][entry.name] = dict(state(module), name=metadata.get('name', entry.name),
                        path=str(entry), removable=repo.source == 'USER' and inside(entry, directory))
            repos.append(item)
    libraries = [{'name': lib.name, 'path': str(Path(bpy.path.abspath(lib.path)).resolve())}
                 for lib in bpy.context.preferences.filepaths.asset_libraries]
    return {'version': bpy.app.version_string, 'modules': modules, 'repos': repos, 'libraries': libraries,
            'config': bpy.utils.user_resource('CONFIG')}


def finished(result, message):
    if 'FINISHED' not in result:
        raise RuntimeError(message + ': ' + str(result))


def save():
    try:
        finished(bpy.ops.wm.save_userpref(), 'Saving preferences failed')
    except Exception as exc:
        raise RuntimeError('Preference-saving failure: ' + str(exc)) from exc


def execute(request):
    op = request['op']
    if op == 'inventory':
        return inventory()
    if op == 'backup':
        config = Path(bpy.utils.user_resource('CONFIG'))
        prefs = config / 'userpref.blend'
        if not prefs.exists():
            return {'backup': None}
        destination = config / 'batch_installer_backups' / (datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.blend')
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(prefs, destination)
        return {'backup': str(destination)}
    if op == 'legacy-install':
        finished(bpy.ops.preferences.addon_install(filepath=request['path'], overwrite=request['replace']), 'Installation failed')
        addon_utils.modules_refresh()
        if request['module'] not in inventory()['modules']:
            raise RuntimeError('Installation finished but Blender could not discover the add-on')
        return {}
    if op == 'enable':
        module = request['module']
        if not addon_utils.check(module)[1]:
            finished(bpy.ops.preferences.addon_enable(module=module), 'Enabling failed')
        if not addon_utils.check(module)[1]:
            raise RuntimeError('Enabling failure: registration did not complete')
        save()
        return state(module)
    if op == 'remove':
        inv = inventory()
        module = request['module']
        if module.startswith('bl_ext.'):
            _, repo_id, ident = module.split('.', 2)
            repo = next(r for r in inv['repos'] if r['id'] == repo_id)
            item = repo['packages'].get(ident)
            if not item or not item['removable']:
                raise RuntimeError('This extension is not a removable user package')
            finished(bpy.ops.extensions.package_uninstall(repo_directory=repo['directory'], pkg_id=ident), 'Uninstall failed')
        else:
            item = inv['modules'].get(module)
            if not item or not item['removable']:
                raise RuntimeError('This add-on is not a removable user package')
            window = bpy.context.window_manager.windows[0]
            with bpy.context.temp_override(window=window, area=window.screen.areas[0]):
                finished(bpy.ops.preferences.addon_remove(module=module), 'Uninstall failed')
        save()
        if Path(item['path']).exists():
            raise RuntimeError('Uninstall incomplete: package files still exist (they may be locked)')
        return {}
    if op in ('library-add', 'library-remove'):
        path = str(Path(request['path']).resolve())
        libraries = bpy.context.preferences.filepaths.asset_libraries
        indices = [i for i, lib in enumerate(libraries) if str(Path(bpy.path.abspath(lib.path)).resolve()) == path]
        if op == 'library-add' and not indices:
            finished(bpy.ops.preferences.asset_library_add(directory=path), 'Library registration failed')
            libraries[-1].name = request['name']
        if op == 'library-remove':
            for index in reversed(indices):
                finished(bpy.ops.preferences.asset_library_remove(index=index), 'Library removal failed')
        save()
        return {}
    raise ValueError('Unknown operation: ' + op)


def main():
    args = sys.argv[sys.argv.index('--') + 1:]
    request = json.loads(Path(args[0]).read_text(encoding='utf-8'))
    try:
        reply = {'ok': True, 'data': execute(request)}
    except Exception as exc:
        traceback.print_exc()
        reply = {'ok': False, 'error': str(exc)}
    reply_path = Path(request['reply'])
    temporary = reply_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(reply), encoding='utf-8')
    temporary.replace(reply_path)
    print('BATCH_ADDONS_JSON: result written', flush=True)
    if not bpy.app.background:
        bpy.ops.wm.quit_blender()


if bpy.app.background:
    main()
else:
    # Command-line scripts run before the GUI event loop starts; defer work so
    # registration and the subsequent quit request run in an initialized window.
    bpy.app.timers.register(main, first_interval=0.25)

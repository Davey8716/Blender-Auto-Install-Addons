"""Blender subprocesses and persistent ownership of extracted asset libraries."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from datetime import datetime, timezone

HELPER = str(Path(__file__).with_name('blender_helper.py'))


class BlenderShutdownCrash(RuntimeError):
    """The helper finished its operation, but Blender exited abnormally afterwards."""
    def __init__(self, op, data, code, output):
        super().__init__(f'{op}: Blender reported completion but exited abnormally (exit {code}).\n{output[-4000:]}')
        self.op, self.data, self.code, self.output = op, data, code, output


class BlenderResultUnknown(RuntimeError):
    """Blender did not provide a complete reply; the operation may have changed state."""


def process(args):
    startup = None
    if os.name == 'nt':
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
    result = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='replace',
                            startupinfo=startup, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=180)
    return result.returncode, result.stdout, result.stderr


def blender_call(executable, op, gui=False, **values):
    with tempfile.TemporaryDirectory(prefix='blender-batch-') as directory:
        request, reply = Path(directory) / 'request.json', Path(directory) / 'reply.json'
        request.write_text(json.dumps(dict(values, op=op, reply=str(reply))), encoding='utf-8')
        args = [executable] + ([] if gui else ['--background'])
        try:
            code, out, err = process(args + ['--python', HELPER, '--', str(request)])
        except subprocess.TimeoutExpired as exc:
            raise BlenderResultUnknown('Blender timed out; operation status is unknown.') from exc
        if not reply.exists():
            raise BlenderResultUnknown('Blender returned no result; operation status is unknown. ' + (err or out)[-4000:])
        try:
            result = json.loads(reply.read_text(encoding='utf-8'))
            if not isinstance(result, dict) or not isinstance(result.get('ok'), bool):
                raise ValueError('Invalid response')
        except (OSError, ValueError) as exc:
            raise BlenderResultUnknown('Blender returned an incomplete or invalid result; operation status is unknown.\n' + (out + err)[-4000:]) from exc
        if not result['ok']:
            raise RuntimeError((result.get('error') or 'Blender operation failed') + '\n' + (out + err)[-4000:])
        if 'data' not in result:
            raise BlenderResultUnknown('Blender returned an incomplete result; operation status is unknown.')
        if code:
            raise BlenderShutdownCrash(op, result['data'], code, out + err)
        return result['data']


def require_closed(executable):
    if os.name != 'nt':
        return
    _, out, err = process(['powershell', '-NoProfile', '-Command',
        "Get-Process blender -ErrorAction SilentlyContinue | ForEach-Object { $_.Path }"])
    target = Path(executable).resolve()
    if any(Path(line.strip()).resolve() == target for line in out.splitlines() if line.strip()):
        raise RuntimeError('Close Blender before changing add-ons or libraries, then try again.')
    if err.strip():
        raise RuntimeError('Could not check whether Blender is running: ' + err.strip())


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def key(path):
    return os.path.normcase(str(Path(path).resolve()))


class InstallDates:
    def __init__(self, filename):
        self.store = LibraryStore(filename)

    def record(self, executable, package, path):
        data = self.store.load()
        identity = json.dumps([key(executable), package.kind, package.package_id])
        data[identity] = {'date': datetime.now(timezone.utc).isoformat(), 'path': key(path)}
        self.store.save(data)

    def remove(self, executable, path):
        data = self.store.load()
        target = key(path)
        data = {identity: record for identity, record in data.items()
                if not (json.loads(identity)[0] == key(executable) and record.get('path') == target)}
        self.store.save(data)

    def display(self, executable, package, status):
        if status not in ('Enabled (saved)', 'Enabled (saved); startup error', 'Installed, disabled',
                          'Multiple installations', 'Library registered', 'Library folder missing'):
            return ''
        if status == 'Multiple installations':
            return 'Unknown'
        try:
            identity = json.dumps([key(executable), package.kind, package.package_id])
            value = self.store.load().get(identity, {}).get('date')
            return datetime.fromisoformat(value).astimezone().strftime('%Y-%m-%d %H:%M') if value else 'Unknown'
        except (OSError, ValueError, TypeError, AttributeError):
            return 'Unknown'


class LibraryStore:
    def __init__(self, filename):
        self.filename = Path(filename)

    def load(self):
        if not self.filename.exists():
            return {}
        return json.loads(self.filename.read_text(encoding='utf-8'))

    def save(self, data):
        self.filename.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.filename.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')
        temporary.replace(self.filename)

    def find(self, identity):
        return self.load().get(identity)

    def managed(self, path):
        return next((item for item in self.load().values() if key(item['path']) == key(path)), None)

    def validate(self, item):
        root, path = Path(item['root']).resolve(), Path(item['path'])
        resolved = path.resolve()
        if path.is_symlink() or resolved.parent != root or resolved == root or key(path) != item['canonical']:
            raise RuntimeError('Refusing to alter an asset folder outside its recorded managed location')
        # Junctions and links in a library must not lead deletion outside the managed tree.
        for entry in path.rglob('*') if path.exists() else []:
            if entry.is_symlink() or getattr(entry, 'is_junction', lambda: False)():
                raise RuntimeError('Managed folder contains a link or junction; remove it manually')
            if not entry.resolve().is_relative_to(resolved):
                raise RuntimeError('Managed folder contains a path outside its tree')
        return resolved

    def extract(self, package, root, replace):
        identity = package.package_id
        record = self.find(identity)
        if record and Path(record['path']).exists() and not replace:
            return record['path'], False
        root = Path(record['root'] if record else root).resolve()
        root.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r'[^A-Za-z0-9_-]+', '_', Path(package.path).stem).strip('_') or 'Library'
        destination = Path(record['path']) if record else root / (stem + '_' + identity[:10])
        if destination.exists():
            if not record:
                raise RuntimeError('Destination already exists and is not owned by this app')
            self.validate(record)
        with tempfile.TemporaryDirectory(prefix='.batch-stage-', dir=root) as temporary:
            staged = Path(temporary) / 'library'
            staged.mkdir()
            with zipfile.ZipFile(package.path) as archive:
                for info in archive.infolist():
                    name = info.filename.replace('\\', '/')
                    parts = PurePosixPath(name).parts
                    if name.startswith('/') or '..' in parts or any(':' in part or part.endswith((' ', '.')) for part in parts):
                        raise RuntimeError('Unsafe path in archive: ' + info.filename)
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise RuntimeError('Archive contains a symbolic link')
                    target = staged.joinpath(*parts)
                    if not target.resolve().is_relative_to(staged.resolve()):
                        raise RuntimeError('Archive path escapes its destination')
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(info) as source, target.open('wb') as output:
                            shutil.copyfileobj(source, output)
            old = Path(temporary) / 'previous'
            if destination.exists():
                destination.rename(old)
            try:
                staged.rename(destination)
                data = self.load()
                data[identity] = {'path': str(destination), 'canonical': key(destination), 'root': str(root),
                                  'archive': package.path, 'name': package.name}
                self.save(data)
            except Exception:
                if destination.exists():
                    shutil.rmtree(destination)
                if old.exists():
                    old.rename(destination)
                raise
        return str(destination), True

    def delete(self, path):
        record = self.managed(path)
        if not record:
            raise RuntimeError('Only folders extracted by this app can be deleted')
        resolved = self.validate(record)
        if resolved.exists():
            shutil.rmtree(resolved)
        self.save({ident: item for ident, item in self.load().items() if key(item['path']) != key(path)})


def installed_items(inventory, store):
    items = []
    for module, info in inventory['modules'].items():
        if info['removable']:
            items.append(dict(info, module=module, kind='Legacy'))
    for repo in inventory['repos']:
        for ident, info in repo['packages'].items():
            if info['removable']:
                items.append(dict(info, module='bl_ext.' + repo['id'] + '.' + ident, kind='Extension'))
    for lib in inventory['libraries']:
        items.append(dict(lib, module='', kind='Asset library', enabled=True, loaded=True,
                          startup_error='', managed=bool(store.managed(lib['path'])), removable=True))
    return sorted(items, key=lambda item: item['name'].lower())


def enablement(info):
    if info['enabled']:
        return 'Enabled (saved); startup error' if info.get('startup_error') else 'Enabled (saved)'
    return 'Installed, disabled'


def status_for(package, inventory, store):
    if package.kind == 'Legacy':
        info = inventory['modules'].get(package.package_id)
        return enablement(info) if info else 'Not installed'
    if package.kind == 'Extension':
        found = [r['packages'][package.package_id] for r in inventory['repos'] if package.package_id in r['packages']]
        return 'Multiple installations' if len(found) > 1 else enablement(found[0]) if found else 'Not installed'
    if package.kind == 'Asset library':
        record = store.find(package.package_id)
        if record and any(key(lib['path']) == key(record['path']) for lib in inventory['libraries']):
            return 'Library registered' if Path(record['path']).exists() else 'Library folder missing'
        return 'Extracted, not registered' if record and Path(record['path']).exists() else 'Not installed'
    return 'Unrecognised'

"""Inspect archives without importing their code or extracting their contents."""
import ast
import os
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from backend import file_hash

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


@dataclass
class Package:
    path: str
    name: str
    kind: str = "Unknown"
    package_id: str = ""
    detail: str = ""
    status: str = "Unknown"


def inspect_archive(path):
    package = Package(str(path), Path(path).name)
    try:
        with zipfile.ZipFile(path) as archive:
            names = [n for n in archive.namelist() if not n.endswith('/') and not n.startswith('__MACOSX/')]
            manifests = [n for n in names if n == 'blender_manifest.toml']
            if manifests:
                manifest = tomllib.loads(archive.read(manifests[0]).decode('utf-8'))
                ident = manifest.get('id', '')
                if manifest.get('type') != 'add-on' or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', ident):
                    package.detail = 'Unsupported extension type or invalid extension ID'
                    return package
                package.kind, package.package_id = 'Extension', ident
                package.name = str(manifest.get('name', ident))
                package.detail = 'Blender extension'
                return package
            roots = {PurePosixPath(n).parts[0] for n in names if len(PurePosixPath(n).parts) > 1 and PurePosixPath(n).parts[1] == '__init__.py'}
            singles = [n for n in names if '/' not in n and n.endswith('.py')]
            candidates = [(root, root + '/__init__.py') for root in sorted(roots)] + [(Path(n).stem, n) for n in singles]
            valid = []
            for ident, filename in candidates:
                # Blender discovers legacy add-on directories with hyphens too.
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', ident):
                    continue
                try:
                    tree = ast.parse(archive.read(filename))
                    for node in tree.body:
                        if isinstance(node, (ast.Assign, ast.AnnAssign)):
                            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                            if any(isinstance(t, ast.Name) and t.id == 'bl_info' for t in targets):
                                info = ast.literal_eval(node.value)
                                if isinstance(info, dict):
                                    valid.append((ident, str(info.get('name', ident))))
                                break
                except (SyntaxError, ValueError, TypeError, UnicodeDecodeError):
                    continue
            if len(valid) == 1:
                package.package_id, package.name = valid[0]
                package.kind, package.detail = 'Legacy', 'Legacy add-on'
            elif len(valid) > 1:
                package.detail = 'Multiple add-ons in one archive; install manually'
            elif any(n.lower().endswith('.zip') for n in names):
                package.detail = 'Contains another ZIP; unpack and scan it separately'
            elif any(n.lower().endswith('.blend') for n in names):
                package.kind = 'Asset library'
                package.package_id = file_hash(path)
                package.detail = 'Extract and register as an asset library; Asset Browser visibility requires marked assets'
            else:
                package.detail = 'No directly installable add-on recognised'
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError, ValueError, KeyError) as exc:
        package.detail = 'Cannot read archive: ' + str(exc)
    return package


def inspect_python(path, directory=False):
    source = Path(path)
    entry = source / '__init__.py' if directory else source
    ident = source.name if directory else source.stem
    try:
        tree = ast.parse(entry.read_bytes(), filename=str(entry))
        metadata = None
        has_metadata = False
        functions = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.add(node.name)
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) and t.id == 'bl_info' for t in targets):
                    has_metadata = True
                    try:
                        metadata = ast.literal_eval(node.value)
                    except (ValueError, TypeError, SyntaxError):
                        pass
        if not has_metadata:
            return None
        package = Package(str(source), source.name)
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', ident):
            package.detail = 'Invalid add-on module name'
        elif not isinstance(metadata, dict) or not {'register', 'unregister'} <= functions:
            package.detail = 'Could not identify add-on metadata and register/unregister functions'
        else:
            package.name = str(metadata.get('name', ident))
            package.kind, package.package_id = 'Legacy', ident
            package.detail = 'Unpacked add-on folder' if directory else 'Standalone Python add-on'
        return package
    except (OSError, SyntaxError, UnicodeError, ValueError):
        return None


def scan_folder(folder):
    packages = []
    for root, directories, files in os.walk(folder, followlinks=False):
        directories[:] = sorted(name for name in directories if not (Path(root) / name).is_symlink())
        files.sort()
        path = Path(root)
        if '__init__.py' in files:
            package = inspect_python(path, directory=True)
            if package:
                packages.append(package)
                directories[:] = []
                continue
        for name in files:
            source = path / name
            if source.is_symlink():
                continue
            if source.suffix.lower() == '.zip':
                packages.append(inspect_archive(source))
            elif source.suffix.lower() == '.py' and name != '__init__.py':
                package = inspect_python(source)
                if package:
                    packages.append(package)
    return packages

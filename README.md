# Blender Batch Add-on Installer

Windows desktop app for scanning Blender add-on archives and unpacked legacy add-ons, and installing selected packages.

## Run

Install Python 3.10 or later, then run:

```powershell
python -m pip install -r requirements.txt
python main.py
```

Choose a Blender executable from the drop-down. Installations in the standard Windows Blender Foundation folder are listed automatically; use **Browse** or type a path for other installations. Browsed and used executables are remembered. In **Install from folder**, choose the parent folder, then scan. The app finds ZIP archives, standalone legacy `.py` add-ons, and unpacked legacy add-on folders with an `__init__.py` entry point. Python entry points must have literal `bl_info` metadata and top-level `register` and `unregister` functions; unsupported layouts need manual installation. Select packages and install them. Existing add-ons are enabled without reinstalling when enabling is checked; replacement is off by default. Errors distinguish installation from enabling and include Blender's output in the results log.

For asset ZIPs, choose a permanent **Asset destination**. The app extracts each library into its own folder and registers it in Blender's Asset Libraries. Identical ZIPs are treated as one library; select only one copy. Keep the destination in place after installation. `.blend` content appears in the Asset Browser only if its creator marked assets. Other content can still be opened or appended in Blender. Archives containing another ZIP must be unpacked manually.

In **Installed items**, click **Refresh installed items** to list user-installed add-ons, extensions, and registered libraries without needing their source ZIPs. Select items to enable or uninstall. Blender's bundled add-ons are excluded. Uninstall asks you to review the selection first. Asset files are retained by default; the optional deletion checkbox applies only to asset folders extracted and recorded by this app. Source ZIPs are always retained.

The installed-items list and scanned archive table are saved as JSON in the app's local data folder and restored when the app opens. They are snapshots; refresh or scan again to see changes made outside the app. Before enabling or uninstalling, the app checks the current Blender inventory.

The scan table ticks packages found in the selected Blender installation. These checkboxes also select packages for installation: use **Clear** before selecting a new batch if needed. Switching Blender executables restores that executable's last scanned view; scan the folder for a version that has no saved view. Refreshing or scanning resets the ticks to the current installation state. Blender executables that share a configuration can share installed items.

Close all instances of the selected Blender executable before changing anything. The app checks for running Blender processes on Windows and backs up an existing `userpref.blend` into the selected Blender configuration's `batch_installer_backups` folder before each batch. It starts hidden Blender interface processes for enabling and removal, supporting add-ons that require keyboard configuration. These processes exit after the operation; allow the batch to finish before opening Blender.

The app uses Blender's user configuration and saves preferences when enabling add-ons. Only install add-ons you trust: enabling an add-on executes its code. Blender 5.2 is the primary target; older versions may not support extensions or the same command-line operations.

Saved enablement and startup registration errors are reported separately. A background status check may fail to register an add-on that requires Blender's interface; consult the details and enable-operation log. Add-on import or compatibility errors cannot be repaired by the installer.

If Blender reports that an operation completed but exits abnormally afterward, the batch log records the shutdown problem separately. The installer rechecks the saved state, using an interface-initialized Blender process when background checks fail. If neither check is reliable, it stops the batch and reports the state as unverified. Check Blender before retrying an operation with an unknown outcome.

Some add-ons can crash Blender during shutdown after their background work accesses Blender data. A completed inventory remains usable in that case and the crash is recorded in the log. Update the affected add-on and check its compatibility with the selected Blender version; the installer cannot repair crashes inside third-party add-ons.

## Verification

```powershell
python -m unittest discover -s tests -v
```

Tests cover enabling already-installed add-ons without replacement, batch error handling, asset duplicate identities, path traversal rejection, destination collisions, and restrictions on file deletion. Blender 5.2 integration was checked with isolated user directories for legacy and extension installation, enabling, removal, asset-library registration/removal, and preference backups. Hard Ops 26.1.5 enabled successfully. The supplied MACHIN3tools 1.11.1 archive failed to import `bpy_types` in Blender 5.2 and is reported as an enabling failure.

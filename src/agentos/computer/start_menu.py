"""Read the Windows Start menu and registered file associations without launching an app."""
import hashlib
import os
from pathlib import Path
import re
import stat


def shortcut_roots():
    for label, key in (('user', 'APPDATA'), ('common', 'ProgramData')):
        base = os.environ.get(key)
        if base:
            root = Path(base) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs'
            if root.is_absolute() and not str(root).startswith('\\\\') and root.resolve() == root:
                yield label, root


def shortcut_files():
    """Opaque IDs include the relative folder, so identically named apps stay distinct."""
    for scope, root in shortcut_roots():
        for current, directories, files in os.walk(root, followlinks=False):
            def regular_entry(name):
                try:
                    attrs = (Path(current) / name).lstat().st_file_attributes
                    return not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT
                except (OSError, AttributeError):
                    return False
            directories[:] = [name for name in directories if regular_entry(name)]
            for name in files:
                path = Path(current) / name
                if path.suffix.lower() != '.lnk' or not regular_entry(name):
                    continue
                relative = path.relative_to(root).as_posix().casefold()
                app_id = hashlib.sha256(f'start-shortcut:{scope}/{relative}'.encode()).hexdigest()
                yield app_id, path


def open_formats():
    """A registered file association is evidence of opening, never of exporting."""
    if os.name != 'nt':
        return {}
    import winreg
    result = {}
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            registered = winreg.OpenKey(hive, r'SOFTWARE\RegisteredApplications')
        except OSError:
            continue
        with registered:
            for i in range(winreg.QueryInfoKey(registered)[1]):
                try:
                    product, key, _ = winreg.EnumValue(registered, i)
                    if not isinstance(key, str):
                        continue
                    with winreg.OpenKey(hive, key + r'\FileAssociations') as associations:
                        extensions = [winreg.EnumValue(associations, j)[0].lower()
                                      for j in range(winreg.QueryInfoKey(associations)[1])]
                    labels = [product]
                    with winreg.OpenKey(hive, key) as capability:
                        try:
                            labels.append(winreg.QueryValueEx(capability, 'ApplicationName')[0])
                        except OSError:
                            pass
                    for label in labels:
                        if isinstance(label, str) and label and not label.startswith('@'):
                            result.setdefault(label.casefold(), set()).update(
                                ext[1:] for ext in extensions if re.fullmatch(r'\.[a-z0-9]{1,12}', ext))
                except OSError:
                    continue
    return result

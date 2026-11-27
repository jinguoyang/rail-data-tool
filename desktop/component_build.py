"""Reuse a versioned management artifact independently of desktop/Agent releases."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
from xml.etree import ElementTree
from zipfile import ZipFile


def prepare_manager(desktop, target, agent_version):
    desktop=Path(desktop)
    version=tomllib.loads((desktop/'manager.toml').read_text('utf8'))['manager']['version']
    if not version or any(c not in '0123456789.' for c in version):
        raise ValueError('Invalid management JAR version')
    cache=desktop/'build'/'manager-package'/('agent-manager-'+version+'.jar')
    if not cache.is_file():
        installed=Path(target)/'agent-manager.jar'
        installed_version=None
        manifest=Path(target)/'component-versions.json'
        if manifest.is_file():
            installed_version=json.loads(manifest.read_text('utf8')).get('manager')
        elif installed.is_file():
            # Migration from the former shared release version.
            with ZipFile(installed) as package:
                for name in package.namelist():
                    if name.endswith('/rail-data-agent/pom.xml'):
                        installed_version=ElementTree.fromstring(package.read(name)).findtext('{*}version')
                        break
        cache.parent.mkdir(parents=True,exist_ok=True)
        if installed.is_file() and installed_version==version:
            shutil.copy2(installed,cache)
        else:
            temporary=cache.with_suffix('.tmp.jar')
            try:
                # A helper-only change must compile even when the Agent ZIP is reused.
                subprocess.run([shutil.which('mvn') or 'mvn','-B','-f',str(desktop.parent/'agent'/'pom.xml'),'package'],check=True,stdout=sys.stderr)
                subprocess.run([sys.executable,str(desktop/'package_manager.py'),str(desktop.parent/'agent'/'target'),str(temporary),agent_version],check=True)
                temporary.replace(cache)
            finally:
                temporary.unlink(missing_ok=True)
    return cache


if __name__=='__main__':
    print(prepare_manager(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3]))

"""Read the desktop release version from project metadata."""

import argparse
from pathlib import Path
import sys
import tomllib
from xml.etree import ElementTree


def read_version():
    module_dir = Path(__file__).resolve().parent
    metadata_dir = module_dir if getattr(sys, 'frozen', False) else module_dir.parent
    with (metadata_dir / 'pyproject.toml').open('rb') as metadata:
        return tomllib.load(metadata)['project']['version']


def prepare_windows_version(pom_path, resource_path):
    version = read_version()
    agent_version = ElementTree.parse(pom_path).getroot().findtext('{*}version')
    if version != agent_version:
        raise SystemExit(f'Desktop version {version} does not match Agent version {agent_version}.')

    parts = version.split('.')
    if len(parts) != 3 or not all(part.isascii() and part.isdigit() for part in parts):
        raise SystemExit(f'Expected a release version in major.minor.patch format, got {version}.')
    numbers = tuple(map(int, parts)) + (0,)
    if any(number > 65535 for number in numbers):
        raise SystemExit(f'Windows file version components must be at most 65535, got {version}.')

    resource_path.parent.mkdir(parents=True, exist_ok=True)
    resource_path.write_text(f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f,
                      flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', 'Rail Data Tool'),
            StringStruct('FileVersion', {version!r}),
            StringStruct('OriginalFilename', 'RailDataTool.exe'),
            StringStruct('ProductName', 'Rail Data Tool'),
            StringStruct('ProductVersion', {version!r}),
        ])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])]),
    ],
)
""", encoding='utf-8')
    return version


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Validate release versions and generate Windows version metadata.')
    parser.add_argument('agent_pom', type=Path)
    parser.add_argument('version_resource', type=Path)
    args = parser.parse_args()
    print(prepare_windows_version(args.agent_pom, args.version_resource))

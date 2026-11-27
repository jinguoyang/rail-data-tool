"""Replace the generated desktop files while retaining local data and custom assets."""

import argparse
from pathlib import Path
import shutil
import tempfile


BUILD_ITEMS = (
    'RailDataTool.exe', 'component-versions.json', 'agent-manager.jar', '_internal', 'agent-package.zip', 'licenses', 'protocols',
    'signal-presets', 'header-presets.json', '使用说明.md',
)


def copy_if_missing(source, destination):
    if not Path(destination).exists():
        shutil.copy2(source, destination)


def publish(staged, target):
    staged = staged.resolve(strict=True)
    target = target.absolute()
    if target.is_symlink() or target.is_junction():
        raise ValueError(f'输出目录不能是符号链接或目录联接：{target}')
    target = target.resolve()
    if target == staged or target.is_relative_to(staged) or staged.is_relative_to(target):
        raise ValueError('构建暂存目录和运行目录必须独立。')

    target.mkdir(parents=True,exist_ok=True)
    transaction = Path(tempfile.mkdtemp(prefix='.rail-build-',dir=target.parent)).resolve(strict=True)
    if transaction.parent != target.parent:
        raise ValueError(f'无法验证临时构建目录：{transaction}')
    candidate = transaction / 'candidate'
    backup = transaction / 'backup'
    replaced = []
    installed = []
    keep_backup = False
    try:
        candidate.mkdir()
        backup.mkdir()
        for name in BUILD_ITEMS:
            source = staged / name
            destination = candidate / name
            previous = target / name
            if previous.is_symlink() or previous.is_junction():
                raise ValueError(f'构建文件不能是符号链接或目录联接：{previous}')
            if source.is_dir():
                shutil.copytree(source,destination)
            else:
                shutil.copy2(source,destination)
            if name in ('protocols','signal-presets') and previous.is_dir():
                shutil.copytree(previous,destination,dirs_exist_ok=True,copy_function=copy_if_missing)

        for name in BUILD_ITEMS:
            current = target / name
            if current.exists():
                current.rename(backup / name)
                replaced.append(name)
            (candidate / name).rename(current)
            installed.append(name)
    except Exception:
        try:
            for name in reversed(installed):
                (target / name).rename(candidate / name)
            for name in reversed(replaced):
                (backup / name).rename(target / name)
        except OSError as rollback_error:
            keep_backup = True
            raise RuntimeError(f'无法恢复旧版程序，备份已保存在 {backup}') from rollback_error
        raise
    finally:
        if not keep_backup:
            shutil.rmtree(transaction)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('staged', type=Path)
    parser.add_argument('target', type=Path)
    args = parser.parse_args()
    publish(args.staged,args.target)

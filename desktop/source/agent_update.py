"""Update an idle managed Agent to the bundled version when connecting."""
import base64
import hashlib
from pathlib import Path
import re
from zipfile import ZipFile
import windows_credentials
from site_service import operate


def version(value):
    return tuple(map(int, value.split('.'))) if re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value or '') else ()


def ensure_current(agent, config, base, progress=None):
    bundle = Path(base) / 'agent-package.zip'
    if not bundle.is_file():
        return config, ''
    with ZipFile(bundle) as archive:
        names = [re.fullmatch(r'rail-data-agent-([0-9]+\.[0-9]+\.[0-9]+)\.jar', name) for name in archive.namelist()]
    releases = [match.group(1) for match in names if match]
    if len(releases) != 1:
        raise ValueError('桌面附带的 Agent 安装包版本无效。')
    target = releases[0]
    if not version(config.get('version')):
        raise ValueError('无法识别当前 Agent 版本，未执行自动升级。')
    if version(config['version']) >= version(target):
        return config, ''
    site = agent.site
    if site.get('mode') != 'ssh' or not site.get('directory') or site.get('ssh_auth') != '密码':
        return config, f'Agent {config["version"]} 可更新至 {target}；请使用已保存密码的 SSH 管理连接完成自动升级。'
    tasks = agent.api('/api/tasks', timeout=15)
    items = tasks if isinstance(tasks, list) else tasks.get('items', [])
    if any(task.get('state') in ('QUEUED', 'RUNNING', 'CANCELLING') for task in items):
        return config, f'Agent 自动升级至 {target}：等待任务空闲，稍后重试。'
    if progress:
        progress(f'正在自动升级 Agent {config["version"]} → {target}…')
    digest = hashlib.sha256()
    with bundle.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    secret = windows_credentials.read(agent.key)
    result = operate(site, secret, 'upgrade', bundle=bundle,
        initial={'version': target, 'sha256': base64.b64encode(digest.digest()).decode('ascii')}, progress=progress)
    if result.get('deferred'):
        return config, f'Agent 自动升级至 {target}：等待任务或下载空闲，稍后重试。'
    agent.close()
    updated = agent.configuration(timeout=15)
    if version(updated.get('version')) < version(target):
        raise ValueError('Agent 自动升级后版本核验失败，请检查服务器服务状态。')
    return updated, ''

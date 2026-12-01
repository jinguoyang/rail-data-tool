"""Agent transport for the native desktop windows."""
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import threading

from ssh_forward import Forward
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, HTTPRedirectHandler, Request, build_opener


class AgentError(ValueError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Agent:
    def __init__(self, site, key=None, *, ssh_secret=None, jump_secret=None):
        self.site = site
        self.key = key
        self.ssh_secret = ssh_secret
        self.jump_secret = jump_secret
        self.forward = None
        self.lock = threading.RLock()
        self.process = None
        self.url = None
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect())

    def connect(self):
        with self.lock:
            return self._connect()

    def _connect(self):
        if self.url and (self.process is None or self.process.poll() is None) and (self.forward is None or self.forward.active):
            return self.url
        if self.site['mode'] == 'http':
            url = self.site['url'].rstrip('/')
            parts = urlsplit(url)
            if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                raise AgentError('请输入 HTTP(S) Agent 地址，例如 https://host:8098')
            self.url = url
            return url
        host = self.site['host']
        user = self.site['user']
        remote = self.site['target']
        if not all(re.fullmatch(r'[A-Za-z0-9_.][A-Za-z0-9_.-]*', item) for item in (host, user, remote)):
            raise AgentError('请输入有效的 SSH 用户名、主机名与 Agent 主机名')
        ssh_port = int(self.site['ssh_port'])
        agent_port = int(self.site['agent_port'])
        if not all(1 <= port <= 65535 for port in (ssh_port, agent_port)):
            raise AgentError('端口应在 1～65535 之间')
        if self.site.get('jump') and self.site.get('ssh_auth') != '密码':
            raise AgentError('通过跳板机连接时，请使用目标服务器的 SSH 密码。')
        if self.site.get('ssh_auth') in ('密码','私钥口令'):
            self._close()
            options = {'jump_secret': self.jump_secret} if self.jump_secret is not None else {}
            self.forward = Forward(self.key,self.site,self.ssh_secret,**options)
            self.url = f'http://127.0.0.1:{self.forward.port}'
            return self.url
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            local = probe.getsockname()[1]
        command = ['ssh', '-N', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                   '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=30',
                   '-o', 'ServerAliveCountMax=2', '-p', str(ssh_port)]
        if self.site.get('identity'):
            command.extend(['-i', str(Path(self.site['identity']).expanduser().resolve())])
        command.extend(['-L', f'127.0.0.1:{local}:{remote}:{agent_port}', f'{user}@{host}'])
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.process = process
        try:
            for _ in range(50):
                if process.poll() is not None:
                    detail = process.stderr.read().decode(errors='replace').strip()
                    raise AgentError('SSH 隧道建立失败：' + detail)
                try:
                    with socket.create_connection(('127.0.0.1', local), timeout=0.2):
                        self.url = f'http://127.0.0.1:{local}'
                        return self.url
                except OSError:
                    time.sleep(0.15)
            raise AgentError('SSH 隧道连接超时')
        except Exception:
            self.close()
            raise

    def close(self):
        with self.lock:
            self._close()

    def _close(self):
        if self.forward is not None:
            self.forward.close()
            self.forward = None
        process, self.process = self.process, None
        self.url = None
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stderr.close()

    def request(self, path, data=None, params=None, headers=None, method=None, timeout=90):
        url = self.connect() + path
        if params:
            url += '?' + urlencode(params)
        body = None if data is None else json.dumps(data, ensure_ascii=False).encode('utf-8')
        request = Request(url, body, {'Accept': 'application/json', **(headers or {})}, method=method)
        if body is not None:
            request.add_header('Content-Type', 'application/json')
        try:
            return self.opener.open(request, timeout=timeout)
        except HTTPError as error:
            with error:
                try:
                    message = json.load(error).get('error', error.reason)
                except (ValueError, AttributeError):
                    message = error.reason
            raise AgentError(f'{message}', error.code) from error

    def api(self, path, data=None, params=None, *, timeout=90):
        with self.request(path, data, params, timeout=timeout) as response:
            return json.load(response)

    def configuration(self, *, timeout=90):
        config = self.api('/api/config',timeout=timeout)
        lines = config.get('lines') if isinstance(config,dict) else None
        if not isinstance(lines,list) or any(not isinstance(line,dict) or 'id' not in line for line in lines):
            raise AgentError('地址可访问，但返回的内容不是有效的 Agent 配置。')
        return config

    def download(self, task, target, progress, stop):
        def check_cancel():
            if stop.is_set():
                raise InterruptedError('已取消下载')

        check_cancel()
        endpoint = '/api/tasks/' + task + '/download'
        target = Path(target)
        partial = target.with_name(target.name + '.part')
        with self.request(endpoint, method='HEAD', timeout=15) as response:
            etag = response.headers['ETag']
            digest = response.headers['X-Content-SHA256']
            size = int(response.headers['Content-Length'])
        check_cancel()
        if not digest or not re.fullmatch(r'[0-9a-f]{64}', digest) or etag != '"' + digest + '"':
            raise AgentError('Agent 未返回有效的结果校验值')
        resume = target.with_name(target.name + '.part.sha256')
        if partial.is_file() and resume.is_file() and resume.read_text('ascii').strip() == digest:
            offset = partial.stat().st_size
        else:
            offset = 0
        if offset > size:
            offset = 0
        if offset == 0:
            partial.unlink(missing_ok=True)
            resume.write_text(digest, 'ascii')
        if offset < size:
            headers = {'Range': f'bytes={offset}-', 'If-Range': etag} if offset else {}
            with self.request(endpoint, headers=headers) as response:
                if response.headers['ETag'] != etag:
                    raise AgentError('Agent 结果已变化，请重新下载')
                if offset and (response.status != 206 or
                               response.headers['Content-Range'] != f'bytes {offset}-{size - 1}/{size}'):
                    raise AgentError('Agent 返回了错误的断点范围')
                with partial.open('ab' if offset else 'wb') as output:
                    while block := response.read(1024 * 1024):
                        check_cancel()
                        output.write(block)
                        offset += len(block)
                        if offset < size:
                            progress(offset, size)
        check_cancel()
        if partial.stat().st_size != size:
            raise AgentError('下载长度不匹配，续传文件已保留')
        progress(size, size)
        check = hashlib.sha256()
        with partial.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                check_cancel()
                check.update(block)
        if check.hexdigest() != digest:
            resume.unlink(missing_ok=True)
            raise AgentError('下载校验失败，请重试完整下载')
        check_cancel()
        os.replace(partial, target)
        resume.unlink(missing_ok=True)
        return target


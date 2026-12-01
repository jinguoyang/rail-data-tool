"""Bounded SSH login shared by server management and port forwarding."""
import errno
import hashlib
import json
import time

import paramiko

import windows_credentials


def jump_credential_key(site_key, jump):
    endpoint = [jump['host'].rstrip('.').casefold(), int(jump['ssh_port']), jump['user']]
    digest = hashlib.sha256(json.dumps(endpoint).encode('utf-8')).hexdigest()
    return f'{site_key}/jump/{digest}'


def connect_ssh(client, site, secret, *, deadline=None, progress=None, jump_secret=None):
    login_deadline = time.monotonic() + 60
    jump = site.get('jump')
    if not jump:
        _login(client, site, secret, deadline if deadline is not None else login_deadline, progress)
        return None
    if deadline is not None:
        login_deadline = min(login_deadline, deadline)

    gateway = paramiko.SSHClient()
    stage = '跳板机登录'
    try:
        gateway.load_system_host_keys()
        if progress:
            progress(f"正在登录跳板机 {jump['host']}:{jump['ssh_port']}…")
        if jump_secret is None:
            jump_secret = windows_credentials.read(jump['credential_key'])
        _login(gateway, jump, jump_secret, login_deadline, None)
        transport = gateway.get_transport()
        transport.set_keepalive(30)
        if progress:
            progress('跳板机登录成功，正在通过跳板机登录目标服务器…')

        def open_target(remaining):
            try:
                return transport.open_channel(
                    'direct-tcpip', (site['host'], int(site['ssh_port'])),
                    ('127.0.0.1', 0), timeout=min(10, remaining))
            except (paramiko.SSHException, OSError, EOFError) as exc:
                raise ValueError(f"跳板机无法转发到目标 SSH {site['host']}:{site['ssh_port']}：{exc}") from exc

        stage = '目标服务器登录'
        _login(client, site, secret, login_deadline, progress, open_target)
        if progress:
            progress('目标服务器登录成功。')
        return gateway
    except (paramiko.SSHException, OSError, EOFError, ValueError) as exc:
        gateway.close()
        raise ValueError(f'{stage}失败：{exc}。请核对该段的 SSH 凭据、主机密钥和转发权限。') from exc
    except BaseException:
        gateway.close()
        raise


def _login(client, site, secret, deadline, progress, open_socket=None):
    auth = site.get('ssh_auth','密码')
    for attempt in (1,2):
        remaining = deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError('SSH 登录超时。')
        if progress:
            progress(f"正在连接 SSH {site['host']}:{site['ssh_port']}（第 {attempt}/2 次）…")
        channel = open_socket(remaining) if open_socket else None
        try:
            kwargs = {'sock': channel} if channel is not None else {}
            client.connect(site['host'],port=int(site['ssh_port']),username=site['user'],
                           password=secret if auth=='密码' else None,
                           passphrase=secret if auth=='私钥口令' else None,
                           key_filename=site.get('identity') if auth=='私钥口令' else None,
                           allow_agent=False,look_for_keys=False,timeout=min(10,remaining),
                           banner_timeout=min(20,remaining),auth_timeout=min(10,remaining),**kwargs)
            return
        except (paramiko.AuthenticationException,paramiko.BadHostKeyException):
            if channel is not None:
                channel.close()
            raise
        except (paramiko.SSHException,OSError,EOFError) as exc:
            if channel is not None:
                channel.close()
            banner = 'Error reading SSH protocol banner' in str(exc)
            session_lost = isinstance(exc,paramiko.SSHException) and str(exc).strip()=='No existing session'
            interrupted = (getattr(exc,'winerror',None) in (10053,10054)
                           or getattr(exc,'errno',None) in (errno.ECONNABORTED,errno.ECONNRESET))
            if not (banner or interrupted or session_lost):
                raise
            client.close()
            if attempt==2 or deadline-time.monotonic()<=1:
                raise ValueError(
                    f"SSH 握手失败（{site['host']}:{site['ssh_port']}）："
                    'SSH 握手未完成，会话已关闭。请核对 SSH 端口、VPN、'
                    f'本机安全软件和服务器 SSH 日志。原始错误：{exc}') from exc
            if progress:
                progress('SSH 握手中断，1 秒后重试…')
            time.sleep(1)

"""Bounded SSH login shared by server management and port forwarding."""
import errno
import time

import paramiko


def connect_ssh(client, site, secret, *, deadline=None, progress=None):
    deadline = deadline if deadline is not None else time.monotonic()+60
    auth = site.get('ssh_auth','密码')
    for attempt in (1,2):
        remaining = deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError('SSH 登录超时。')
        if progress:
            progress(f"正在连接 SSH {site['host']}:{site['ssh_port']}（第 {attempt}/2 次）…")
        try:
            client.connect(site['host'],port=int(site['ssh_port']),username=site['user'],
                           password=secret if auth=='密码' else None,
                           passphrase=secret if auth=='私钥口令' else None,
                           key_filename=site.get('identity') if auth=='私钥口令' else None,
                           allow_agent=False,look_for_keys=False,timeout=min(10,remaining),
                           banner_timeout=min(20,remaining),auth_timeout=min(10,remaining))
            return
        except (paramiko.AuthenticationException,paramiko.BadHostKeyException):
            raise
        except (paramiko.SSHException,OSError,EOFError) as exc:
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

"""Site lifecycle operations sent through a host-key-verified SSH session."""
import base64
import json
from pathlib import Path
import shlex
import uuid
import time
import socket
import threading
import sys
import hashlib
import stat
import posixpath
from ssh_connection import connect_ssh

def read_command(channel, deadline, progress=None):
    """Drain both SSH streams so a full stderr window cannot block stdout."""
    output = bytearray()
    errors = bytearray()
    stage_buffer = bytearray()
    try:
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError('远程执行超时，请检查服务器上的 Java、sudo 权限及目录所在磁盘。')
            received = False
            if channel.recv_ready():
                output.extend(channel.recv(65536))
                received = True
            if channel.recv_stderr_ready():
                block = channel.recv_stderr(65536)
                errors.extend(block)
                stage_buffer.extend(block)
                while b'\n' in stage_buffer:
                    line, _, rest = stage_buffer.partition(b'\n')
                    stage_buffer[:] = rest
                    if progress and line.startswith(b'RAIL_STAGE:'):
                        progress(line[len(b'RAIL_STAGE:'):].decode('utf8',errors='replace').strip())
                received = True
            if len(output) + len(errors) > 4 * 1024 * 1024:
                raise ValueError('远程输出超过限制，请检查服务器日志。')
            if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                break
            if not received:
                time.sleep(.05)
        code = channel.recv_exit_status()
        if code in (124,137):
            raise TimeoutError('服务器上的 Java 管理操作已超时。')
        if code:
            message = errors.decode('utf8',errors='replace').strip()
            raise ValueError(message if message else f'远程执行失败（退出码 {code}）。')
        return bytes(output)
    finally:
        channel.close()


JAVA_DISCOVERY = r"""
candidate=''
if [ -n "$JAVA_HOME" ] && [ -x "$JAVA_HOME/bin/java" ]; then
    candidate="$JAVA_HOME/bin/java"
else
    candidate="$(command -v java 2>/dev/null || true)"
fi
case "$candidate" in
    /*) ;;
    *) printf '%s\n' '找不到 Java。请安装 Java 8+，并为 SSH 登录用户配置 JAVA_HOME 或 PATH。' >&2; exit 127 ;;
esac
if command -v readlink >/dev/null 2>&1; then
    resolved="$(readlink -f "$candidate")"
    if [ -n "$resolved" ]; then candidate="$resolved"; fi
fi
if [ ! -x "$candidate" ]; then
    printf '%s\n' 'Java 路径无效或不可执行，请检查 JAVA_HOME。' >&2
    exit 127
fi
printf 'RAIL_JAVA_PATH=%s\n' "$candidate"
"""


def locate_java(client, deadline):
    _, output, _ = client.exec_command('bash -lc '+shlex.quote(JAVA_DISCOVERY),
                                       timeout=min(15,max(1,deadline-time.monotonic())))
    response=read_command(output.channel,min(deadline,time.monotonic()+15)).decode('utf8',errors='replace')
    paths=[line.partition('=')[2] for line in response.splitlines() if line.startswith('RAIL_JAVA_PATH=')]
    if not paths or not paths[-1].startswith('/') or any(ord(c)<32 for c in paths[-1]):
        raise ValueError('未取得有效的 Java 绝对路径，请检查服务器 JAVA_HOME。')
    return paths[-1]


def shell_command(client, command, deadline):
    _, output, _ = client.exec_command(command,timeout=min(20,max(1,deadline-time.monotonic())))
    return read_command(output.channel,deadline).decode('utf8',errors='replace').strip()


def cached_manager(client, sftp, helper, upload, deadline, report):
    """Keep one verified manager JAR per SSH account, replacing it atomically."""
    report('正在读取 SSH 用户主目录…')
    home=sftp.normalize('.')
    cache='/tmp/.rail-data-tool'
    report(f'正在检查服务器缓存目录：{cache}')
    try:
        sftp.mkdir(cache,mode=0o700)
    except OSError as exc:
        if exc.errno not in (None,17):
            raise OSError(exc.errno,f'无法创建服务器缓存目录 {cache}：{exc}') from exc
        try:
            info=sftp.lstat(cache)
        except OSError as missing:
            raise OSError(missing.errno,f'无法读取服务器缓存目录 {cache}：{missing}') from missing
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=sftp.stat(home).st_uid:
            raise ValueError('管理程序缓存目录归属无效。')
    sftp.chmod(cache,0o700)
    remote=posixpath.join(cache,'agent-manager.jar')
    lock=posixpath.join(cache,'manager.lock')
    digest=hashlib.sha256()
    with Path(helper).open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):
            digest.update(block)
    expected=digest.hexdigest()
    quoted=shlex.quote(remote)
    report('正在核对服务器管理 JAR 的 SHA-256…')
    check=f'if [ -L {quoted} ]; then exit 1; elif [ -f {quoted} ]; then sha256sum -- {quoted}; fi'
    current=shell_command(client,'flock -x '+shlex.quote(lock)+' sh -c '+shlex.quote(check),deadline)
    if current.split()[:1]==[expected]:
        report('服务器已有相同管理 JAR，直接复用。')
    else:
        temporary=upload(helper,'.jar',directory=cache)
        temp=shlex.quote(temporary)
        publish=(f'set -e; sha256sum -- {temp} | grep -q {shlex.quote("^"+expected+" ")}; '
                 f'[ ! -L {quoted} ]; mv -f -- {temp} {quoted}')
        shell_command(client,'flock -x '+shlex.quote(lock)+' sh -c '+shlex.quote(publish),deadline)
        report('管理 JAR 缓存已更新，仅保留当前文件。')
    return remote,lock,expected


def operate(site, password, action, bundle=None, targets=None, initial=None, progress=None, *, jump_secret=None):
    import paramiko
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    stages = []
    sftp = None
    gateway = None
    phase = 'SSH 登录'
    timeout = 600 if action=='upgrade' else 90 if action in ('check','precheck') else 300
    deadline = time.monotonic() + timeout
    watchdog = threading.Timer(timeout,client.close)
    watchdog.daemon = True
    watchdog.start()

    def report(message):
        nonlocal phase
        phase = message
        if progress:
            progress(message)

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError(f'{phase}超时。')
        return min(20,seconds)

    try:
        report('正在连接 SSH…')
        gateway = connect_ssh(client,site,password,deadline=deadline,progress=report,jump_secret=jump_secret)
        base=Path(__file__).resolve().parents[1] if not getattr(sys,'frozen',False) else Path(sys.executable).parent
        helper=base/'agent-manager.jar'
        if not helper.is_file():
            raise ValueError(f'缺少 Java 管理程序：{helper}')
        phase = '定位服务器 Java'
        report('正在读取登录环境并定位 Java…')
        java = locate_java(client,deadline)
        report(f'已找到 Java：{java}')
        phase = '打开 SFTP 通道'
        report('SSH 已连接，正在打开文件传输通道…')
        transport = client.get_transport()
        transfer_channel = transport.open_session(timeout=remaining())
        transfer_channel.settimeout(remaining())
        transfer_channel.invoke_subsystem('sftp')
        sftp = paramiko.SFTPClient(transfer_channel)

        def upload(local, suffix, directory=None):
            nonlocal phase
            if suffix=='.jar' and action not in ('check','install','upgrade'):
                raise ValueError('管理程序尚未准备就绪，请先点击「测试」或新增 Agent 的「保存」更新管理 JAR，再重试当前操作。')
            label = '上传 Java 管理程序' if suffix=='.jar' else '上传 Agent 安装包'
            phase = label
            remote=posixpath.join(directory or '/tmp','rail-agent-'+uuid.uuid4().hex+suffix)
            total=Path(local).stat().st_size
            report(label+'… 0%')
            last_report=0.0
            with Path(local).open('rb') as src, sftp.file(remote,'wx') as out:
                stages.append(remote)
                sftp.chmod(remote,0o600)
                out.set_pipelined(True)
                sent=0
                while True:
                    sftp.get_channel().settimeout(remaining())
                    block=src.read(65536)
                    if not block:
                        break
                    out.write(block)
                    sent += len(block)
                    now=time.monotonic()
                    if now-last_report>=.3 or sent==total:
                        report(f'{label}… {sent/max(total,1):.0%}')
                        last_report=now
            return remote
        phase = '核对管理 JAR 缓存'
        remote_helper,cache_lock,helper_hash=cached_manager(client,sftp,helper,upload,deadline,report)
        # A successful cache update has renamed its temporary upload into the retained JAR.
        stages.clear()
        archive=upload(bundle,'.zip') if action in ('install','upgrade') else None
        if action=='upgrade':
            # Reserve a full management deadline after transfer for restart and rollback.
            remaining()
            watchdog.cancel()
            timeout = 300
            deadline = time.monotonic() + timeout
            watchdog = threading.Timer(timeout, client.close)
            watchdog.daemon = True
            watchdog.start()
        request=dict(directory=site['directory'],port=site['agent_port'],user=site['user'],
                     action=action,archive=archive,targets=targets,initial=initial,java=java)
        encoded=base64.b64encode(json.dumps(request).encode()).decode()
        program=shlex.quote(java)+' -cp '+shlex.quote(remote_helper)+' com.crrc.phm.download.AgentManager '+shlex.quote(encoded)
        privileged=action in ('check','precheck','credentials','configure-port','install','upgrade','start','restart','uninstall','preview','abort','finish') and site['user']!='root'
        if privileged:
            program="sudo -S -p '' -- "+program
        # Keep the JAR stable throughout JVM startup and management execution.
        verify=('set -e; sha256sum -- '+shlex.quote(remote_helper)+' | grep -q '+
                shlex.quote('^'+helper_hash+' ')+' || '
                '{ echo "管理 JAR 已被其他连接更新，请重试。" >&2; exit 1; }; '+program)
        program='flock -x '+shlex.quote(cache_lock)+' sh -c '+shlex.quote(verify)
        phase = 'sudo 验证及启动 Java' if privileged else '启动 Java 管理程序'
        report(phase+'…')
        # Coreutils timeout also bounds the remote JVM after an SSH disconnect.
        program = "if command -v timeout >/dev/null 2>&1; then timeout "+str(max(1,int(deadline-time.monotonic())))+"s "+program+"; else "+program+"; fi"
        inp,out,err=client.exec_command(program,timeout=remaining())
        if privileged:
            inp.write(password+'\n')
            inp.flush()
        inp.channel.shutdown_write()
        def remote_progress(message):
            nonlocal phase
            phase = message
            report(message)
        response=read_command(out.channel,deadline,progress=remote_progress)
        phase = '解析服务器返回结果'
        report(phase+'…')
        result=json.loads(response)
        if isinstance(result,dict) and action in ('check','install','upgrade','start'):
            result['host_key']=base64.b64encode(client.get_transport().get_remote_server_key().asbytes()).decode('ascii')
        return result
    except (socket.timeout, TimeoutError, EOFError) as exc:
        raise TimeoutError(f'{phase}超时。已结束本次等待，请检查连接、sudo 权限和服务器磁盘后重试。') from exc
    except OSError as exc:
        path = f'；文件或目录：{exc.filename}' if exc.filename else ''
        raise OSError(exc.errno,f'Agent {site["host"]}，阶段「{phase}」失败{path}；原始错误：{exc}') from exc
    finally:
        try:
            if sftp is not None:
                report('清理服务器临时文件…')
                sftp.get_channel().settimeout(2)
                for remote in stages:
                    try:
                        sftp.remove(remote)
                    except (OSError,EOFError):
                        break
                sftp.close()
        except (OSError,EOFError):
            pass
        finally:
            watchdog.cancel()
            try:
                client.close()
            finally:
                if gateway is not None:
                    gateway.close()



def detected_site(site, info):
    """Apply verified deployment details to the desktop connection record."""
    details = dict(site, directory=info['directory'])
    if info['port'] is not None:
        details.update(agent_port=str(info['port']), settings=info['settings'])
    if info.get('instance'):
        details['instance'] = info['instance']
    if info.get('host_key'):
        details['host_key'] = info['host_key']
    return details


def detect(site, key, secret, info=None, include_disk=False, progress=None, *, jump_secret=None):
    """Read the Linux service, Agent endpoint and enabled HDFS roots."""
    from agent_client import Agent

    if info is None:
        options = {'jump_secret': jump_secret} if jump_secret is not None else {}
        info = operate(site,secret,'check',progress=progress,**options)
    configured_port = site.get('agent_port') if site.get('instance') else None
    site = detected_site(site,info)
    if configured_port is not None:
        site['agent_port'] = configured_port
    checks = ['跳板机登录正常', '目标服务器 SSH 登录正常'] if site.get('jump') else ['SSH 连接正常']
    result = dict(info=info,site=site,checks=checks,config=None,disk=None,passed=False)
    if info['problem']:
        checks.append(info['problem'])
    elif not info['installed']:
        checks.append('指定目录尚未安装 Agent。')
    elif not info['process']:
        checks.append('已检测到 Agent 部署目录，服务尚未运行。'
                      if info['registered'] else '已检测到 Agent 部署目录，systemd 服务尚未注册。')
    if not info['process'] or info['problem']:
        return result

    checks.append('systemd 服务正在运行' if info['registered'] else 'Agent 进程正在运行，systemd 服务尚未注册')
    options = {'jump_secret': jump_secret} if jump_secret is not None else {}
    agent = Agent(site,key,ssh_secret=secret,**options)
    try:
        if progress: progress('正在检测 Agent HTTP 接口…')
        config = agent.configuration(timeout=10)
        pid = config.get('pid')
        if pid and str(pid)!=str(info['pid']):
            raise ValueError('HTTP 响应与所选 systemd 主进程不一致。')
        result['config'] = config
        checks.append('HTTP 通讯正常' if pid else 'HTTP 可达，旧版服务身份未验证')
        if progress: progress('正在检测 HDFS 可读性…')
        if config.get('agentHdfsHealth'):
            agent.api('/api/health/hdfs',timeout=10)
        elif config['lines']:
            # Older Agents require a line identifier to browse their configured root.
            # Use one request for compatibility; do not probe each line separately.
            agent.api('/api/files',params={'line':config['lines'][0]['id'],'path':''},timeout=10)
        else:
            raise ValueError('旧版 Agent 未配置可用于 HDFS 检测的浏览入口，请升级 Agent。')
        checks.append('HDFS 可读')
        if include_disk:
            disk = agent.api('/api/disk',timeout=10)
            if not isinstance(disk,dict) or not isinstance(disk.get('usable'),(int,float)):
                raise ValueError('Agent 返回的磁盘状态无效。')
            result['disk'] = disk
        result['passed'] = True
    except Exception as exc:
        checks.append(f'Agent 检测失败：{exc}')
    finally:
        agent.close()
    return result

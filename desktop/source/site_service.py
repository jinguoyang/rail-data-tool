"""Site lifecycle operations sent through a host-key-verified SSH session."""
import base64
import json
from pathlib import Path
import shlex
import uuid

def operate(site, password, action, bundle=None, targets=None, initial=None):
    import paramiko
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    stages = []
    try:
        client.connect(site['host'],port=int(site['ssh_port']),username=site['user'],
                       password=password,look_for_keys=False,allow_agent=False,timeout=10,
                       banner_timeout=10,auth_timeout=10)
        base=Path(__file__).resolve().parents[1] if not getattr(__import__('sys'),'frozen',False) else Path(__import__('sys').executable).parent
        helper=base/'agent-manager.jar'
        if not helper.is_file():
            raise ValueError(f'缺少 Java 管理程序：{helper}')
        def upload(local, suffix):
            remote='/tmp/rail-agent-'+uuid.uuid4().hex+suffix
            with client.open_sftp() as sftp, Path(local).open('rb') as src, sftp.file(remote,'wx') as out:
                stages.append(remote)
                sftp.chmod(remote,0o600)
                __import__('shutil').copyfileobj(src,out)
            return remote
        remote_helper=upload(helper,'.jar')
        archive=upload(bundle,'.zip') if action=='install' else None
        request=dict(directory=site['directory'],port=site['agent_port'],user=site['user'],
                     action=action,archive=archive,targets=targets,initial=initial)
        encoded=base64.b64encode(json.dumps(request).encode()).decode()
        program='java -cp '+shlex.quote(remote_helper)+' com.crrc.phm.download.AgentManager '+shlex.quote(encoded)
        privileged=action in ('precheck','install','start','restart','uninstall','preview','abort','finish') and site['user']!='root'
        if privileged:
            program="sudo -S -p '' -- "+program
        inp,out,err=client.exec_command(program,timeout=300)
        if privileged:
            inp.write(password+'\n')
            inp.flush()
        inp.channel.shutdown_write()
        response=out.read()
        error=err.read().decode(errors='replace')
        if out.channel.recv_exit_status():
            raise ValueError(error.strip().splitlines()[-1] if error.strip() else '远端操作失败')
        result=json.loads(response)
        if isinstance(result,dict) and action in ('check','install','start'):
            result['host_key']=base64.b64encode(client.get_transport().get_remote_server_key().asbytes()).decode('ascii')
        return result
    finally:
        try:
            if stages:
                with client.open_sftp() as sftp:
                    for remote in stages:
                        try: sftp.remove(remote)
                        except OSError: pass
        finally:
            client.close()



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


def detect(site, key, secret, info=None, include_disk=False):
    """Read the Linux service, Agent endpoint and enabled HDFS roots."""
    from agent_client import Agent

    if info is None:
        info = operate(site,secret,'check')
    site = detected_site(site,info)
    checks = ['SSH 连接正常']
    result = dict(info=info,site=site,checks=checks,config=None,disk=None)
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
    agent = Agent(site,key,ssh_secret=secret)
    try:
        config = agent.configuration(timeout=10)
        pid = config.get('pid')
        if pid and str(pid)!=str(info['pid']):
            raise ValueError('HTTP 响应与所选 systemd 主进程不一致。')
        result['config'] = config
        checks.append('HTTP 通讯正常' if pid else 'HTTP 可达，旧版服务身份未验证')
        if not config['lines']:
            checks.append('HDFS 未验证（无启用线路）')
        for line in config['lines']:
            name = line.get('name',line['id'])
            try:
                if pid:
                    agent.api('/api/health/hdfs',params={'line':line['id']},timeout=10)
                elif config.get('sharedHdfsRoot') and 'browsePrefix' not in line:
                    checks.append(f'{name} 线路根目录未验证')
                    continue
                else:
                    agent.api('/api/files',params={'line':line['id'],'path':line.get('browsePrefix','')},timeout=10)
                checks.append(f'{name} HDFS 可读')
            except (ValueError,OSError) as exc:
                checks.append(f'{name} HDFS 检测失败：{exc}')
        if include_disk:
            disk = agent.api('/api/disk',timeout=10)
            if not isinstance(disk,dict) or not isinstance(disk.get('usable'),(int,float)):
                raise ValueError('Agent 返回的磁盘状态无效。')
            result['disk'] = disk
    except Exception as exc:
        checks.append(f'Agent 检测失败：{exc}')
    finally:
        agent.close()
    return result

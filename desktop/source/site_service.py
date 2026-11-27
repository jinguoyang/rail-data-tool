"""Site lifecycle operations sent through a host-key-verified SSH session."""
import base64
import json
from pathlib import Path
import shlex
import uuid

# This helper runs on Linux under python3. Site values travel through stdin.
REMOTE = r'''
import base64, configparser, fcntl, hashlib, json, os, pwd, re, secrets, shutil, sqlite3, stat, subprocess, sys, time, urllib.request, zipfile
from pathlib import Path
r=json.loads(base64.b64decode(sys.argv[1]))
root=Path(r['directory'])
if not re.fullmatch(r'/[A-Za-z0-9_./-]+',str(root)) or root != root.resolve() or len(root.parts)<3:
    raise ValueError('请输入至少两级的真实绝对部署目录')
unit='raw-data-download.service'
unitfile=Path('/etc/systemd/system')/unit
def ctl(*args):
    return subprocess.check_output(['systemctl',*args],stderr=subprocess.STDOUT,timeout=60).decode().strip()
def prop(key):
    return ctl('show','-p',key,'--value',unit)
def config():
    src=root/'config.properties'
    p=configparser.RawConfigParser(strict=False)
    p.read_string('[site]\n'+src.read_text('utf-8'))
    values=dict(p['site'])
    db=root/'config.properties.sqlite'
    if db.is_file():
        with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as conn:
            row=conn.execute('select properties from site_config where id=1').fetchone()
        if row:
            p.read_string('[site]\n'+row[0])
            values.update(p['site'])
    return {k:v.replace('\\:',':') for k,v in values.items() if k in ('http.port','hdfs.browse.root','jobs.directory','retention.days','retention.bytes','limits.free.bytes','disk.warn.free.bytes','disk.warn.free.percent')}
def ensure_bound():
    if prop('WorkingDirectory')!=str(root):
        raise ValueError('systemd 服务登记的部署目录与站点目录不一致')
def service_exists():
    return subprocess.run(['systemctl','cat',unit],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10).returncode==0
def installed():
    jars=(*root.glob('rail-data-agent-*.jar'), *root.glob('raw-data-download-*.jar'))
    return (root/'config.properties').is_file() and (root/'start.sh').is_file() and any(jar.is_file() for jar in jars)
def instance():
    machine=Path('/etc/machine-id')
    value=machine.read_text().strip() if machine.is_file() else ''
    return hashlib.sha256((value+'\\0'+str(root)).encode()).hexdigest() if value else None
def state():
    registered=service_exists()
    bound=registered and prop('WorkingDirectory')==str(root)
    complete=installed()
    info=dict(installed=complete, registered=bound, process=False, pid=0, instance=instance(),
              directory=str(root), port=None, settings={}, problem=None)
    if registered and not bound:
        info['problem']='已有 systemd 服务绑定了另一部署目录，请核对服务器和部署目录。'
    elif not complete and (bound or root.exists() and (not root.is_dir() or any(root.iterdir()))):
        info['problem']='指定目录含有文件或服务记录，无法识别为完整的 Agent 部署。'
    if not complete or info['problem']: return info
    values=config()
    live=runtime_info()
    if bound:
        pid=int(prop('MainPID') or 0)
        running=pid>0 and prop('ActiveState')=='active'
    else:
        pid=runtime_pid(live)
        running=pid>0
    port=live['port'] if pid and str(pid)==str(live.get('pid')) else values.get('http.port',8099 if any(root.glob('rail-data-agent-*.jar')) else 8098)
    return dict(info,port=int(port),settings=values,pid=pid,process=running)
act=r['action']
marker=root/'.rail-uninstall-maintenance'
receipt=root/'.rail-install-owner.json'
runtime=root/'.rail-agent-runtime.json'
journal_dir=Path('/var/lib/rail-data-lifecycle')
journal=journal_dir/'uninstall.json'
dropin=unitfile.parent/(unit+'.d')/'90-rail-uninstall.conf'

def write_json(path, value):
    temp=path.with_name(path.name+'.'+secrets.token_hex(8))
    with temp.open('x') as out:
        json.dump(value,out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp,path)
    fd=os.open(path.parent,os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)

def runtime_info():
    if not runtime.is_file() or runtime.is_symlink(): return {}
    try: return json.loads(runtime.read_text())
    except (ValueError,OSError): return {}

def runtime_pid(live):
    pid=str(live.get('pid',''))
    if not pid.isdigit(): return 0
    proc=Path('/proc')/pid
    try:
        command=(proc/'cmdline').read_bytes().split(b'\\0')
        jars={path.name for path in root.glob('rail-data-agent-*.jar')}
        if (proc/'cwd').resolve(strict=True)==root and b'-jar' in command:
            index=command.index(b'-jar')
            if index+1<len(command) and Path(os.fsdecode(command[index+1])).name in jars:
                return int(pid)
    except OSError:
        pass
    return 0

def identity(path):
    try: info=path.lstat()
    except FileNotFoundError: return None
    if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError('路径是符号链接或特殊文件：'+str(path))
    return [info.st_dev,info.st_ino,stat.S_IFMT(info.st_mode)]

if act in ('install','start','preview','uninstall','abort','finish'):
    journal_dir.mkdir(mode=0o700,exist_ok=True)
    lock=(journal_dir/'lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX)
    if act in ('install','start') and journal.exists():
        raise ValueError('服务器上有未完成的卸载，请先继续卸载')

def installation_jobs(value):
    data=Path(value)
    if (not data.is_absolute() or data.resolve()!=data or len(data.parts)<3
            or data==root or root.is_relative_to(data)):
        raise ValueError('请输入独立的绝对结果目录。')
    if data.exists() and (not data.is_dir() or any(data.iterdir())):
        raise ValueError('结果目录必须为空目录或尚未创建。')
    return data

if act=='precheck':
    info=state()
    if info['problem']: raise ValueError(info['problem'])
    if info['installed']: raise ValueError('此目录已有 Agent。创建连接导入后，再检查结果目录迁移。')
    data=installation_jobs(r['initial']['path'])
    minimum=int(r['initial']['minimumBytes'])
    anchor=data
    while not anchor.exists(): anchor=anchor.parent
    if not anchor.is_dir() or not os.access(anchor,os.W_OK | os.X_OK):
        raise ValueError('目标目录或其上级不可写入或进入。')
    available=shutil.disk_usage(anchor).free
    print(json.dumps(dict(targetUsableBytes=available,minimumBytes=minimum,
                          remainingBytes=available,ready=available>=minimum,migrationRequired=False,sourceBytes=0)))
    sys.exit()

if act=='install':
    if unitfile.exists() or service_exists() or root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError('部署目录或服务在检测后发生变化，请重新创建连接。')
    port=int(r['port'])
    if not 1<=port<=65535: raise ValueError('通讯端口无效')
    created_root=not root.exists()
    if created_root: root.mkdir(parents=True)
    created_unit=False
    try:
        with zipfile.ZipFile(r['archive']) as archive:
            for item in archive.infolist():
                if not (root/item.filename).resolve().is_relative_to(root): raise ValueError('安装包路径无效')
            archive.extractall(root)
        svc=pwd.getpwnam(r['user'])
        if svc.pw_uid==0:
            try: svc=pwd.getpwnam('phm-download')
            except KeyError:
                subprocess.run(['useradd','--system','--no-create-home','--shell','/usr/sbin/nologin','phm-download'],check=True)
                svc=pwd.getpwnam('phm-download')
        defaults=(root/'config.example.properties').read_text()
        defaults=re.sub(r'^http.port=.*','http.port='+str(port),defaults,flags=re.M)
        for key,value in r['initial'].items():
            if any(ord(c)<32 for c in value): raise ValueError('站点配置含无效字符')
            pattern=r'^'+re.escape(key)+r'=.*$'
            if re.search(pattern,defaults,flags=re.M):
                defaults=re.sub(pattern,lambda _:key+'='+value,defaults,flags=re.M)
            else: defaults+='\n'+key+'='+value+'\n'
        (root/'config.properties').write_text(defaults)
        data=installation_jobs(config()['jobs.directory'])
        created_data=not data.exists()
        if created_data:
            data.mkdir(parents=True,exist_ok=False)
            owner=secrets.token_hex(16)
            with (data/'.rail-install-owner').open('x') as out: out.write(owner)
            write_json(receipt,{'directory':str(data),'identity':identity(data),'owner':owner})
        os.chown(data,svc.pw_uid,svc.pw_gid)
        (root/'agent.env').write_text('RAW_DOWNLOAD_ADMIN_TOKEN='+secrets.token_hex(24)+'\n')
        os.chmod(root/'agent.env',0o600)
        template=(root/unit).read_text().replace('/opt/phm/raw-data-download', '/data/tools/raw-data-agent').replace('/data/tools/raw-data-agent',str(root)).replace('/etc/phm-raw-download.env',str(root/'agent.env'))
        template=re.sub(r'^User=.*','User='+svc.pw_name,template,flags=re.M)
        template=re.sub(r'^Group=.*\n','',template,flags=re.M)
        os.chown(root,svc.pw_uid,svc.pw_gid)
        with unitfile.open('x') as f: f.write(template)
        created_unit=True
        ctl('daemon-reload')
        ctl('enable','--now',unit)
    except Exception:
        if created_unit:
            subprocess.run(['systemctl','disable','--now',unit],stdout=subprocess.DEVNULL)
            unitfile.unlink()
            ctl('daemon-reload')
        if created_root: shutil.rmtree(root)
        raise
elif act=='start':
    inspected=state()
    if inspected['problem'] or not inspected['installed']:
        raise ValueError(inspected['problem'] or '指定目录尚未安装 Agent。')
    if inspected['process']:
        print(json.dumps(inspected));sys.exit()
    if not inspected['registered']:
        # Install the known unit definition; imported directory contents never become privileged unit text.
        account=r['user'] if r['user']!='root' else 'phm-download'
        pwd.getpwnam(account)
        unit_text='[Unit]\nDescription=Rail data Agent\nAfter=network-online.target\n[Service]\nType=simple\nUser='+account+'\nWorkingDirectory='+str(root)+'\nEnvironmentFile=-/etc/phm-raw-download.env\nEnvironmentFile=-'+str(root/'agent.env')+'\nExecStart=/bin/bash '+str(root/'start.sh')+'\nRestart=on-failure\nUMask=0077\n[Install]\nWantedBy=multi-user.target\n'
        with unitfile.open('x') as f: f.write(unit_text)
        ctl('daemon-reload')
        ctl('enable',unit)
    ensure_bound()
    ctl('start',unit)
    for _ in range(25):
        if state()['process']: break
        if prop('ActiveState')=='failed': break
        time.sleep(0.2)
elif act in ('preview','uninstall','abort'):
    operation=r.get('targets')
    if not isinstance(operation,str) or not re.fullmatch(r'[0-9a-f]{32}',operation):
        raise ValueError('卸载操作编号无效')
    plan=json.loads(journal.read_text()) if journal.exists() else None
    if plan and (plan['id']!=operation or plan['root']!=str(root)):
        raise ValueError('另一个卸载操作尚未结束')
    if not plan:
        if act=='abort':
            print('true');sys.exit()
        if act!='preview': raise ValueError('找不到卸载记录')
        ensure_bound()
        if Path(prop('FragmentPath'))!=unitfile or not identity(unitfile):
            raise ValueError('无法核对 systemd 服务定义')
        plan={'id':operation,'root':str(root),'rootId':identity(root),'unitId':identity(unitfile),
              'phase':'drain','pending':config().get('jobs.directory',''),
              'unitSha':hashlib.sha256(unitfile.read_bytes()).hexdigest()}
        write_json(journal,plan)
    elif plan['phase']=='done':
        if act=='abort': raise ValueError('服务器已卸载完成，请继续收尾')
        print(json.dumps(plan));sys.exit()
    unit_identity=identity(unitfile)
    changed_unit=unit_identity and hashlib.sha256(unitfile.read_bytes()).hexdigest()!=plan['unitSha']
    if changed_unit or identity(root) not in (None,plan['rootId']) or unit_identity not in (None,plan['unitId']):
        raise ValueError('部署目录或服务定义已被替换，暂停卸载')
    if act=='preview' and plan['phase'] in ('stopping','deleting'):
        print(json.dumps(plan));sys.exit()
    if act=='abort':
        if plan['phase'] not in ('drain','ready'): raise ValueError('已开始停服，请继续原卸载操作')
        if marker.is_file() and marker.read_text()==operation: marker.unlink()
        journal.unlink()
        print('true');sys.exit()

    def drain_status():
        pid=int(prop('MainPID') or 0)
        if not pid and prop('ActiveState') in ('inactive','failed'):
            return None
        port=state()['port']
        req=urllib.request.Request('http://127.0.0.1:'+str(port)+'/api/maintenance',
                                   headers={'X-Rail-Maintenance':operation})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=5) as res:
                live=json.load(res)
        except OSError as exc:
            raise ValueError('无法核验运行中 Agent 的排空状态。请核对实际端口，旧版须先安排停服') from exc
        if str(live['pid'])!=str(pid): raise ValueError('HTTP 响应与 systemd 主进程不一致')
        return live

    if plan['phase'] in ('drain','ready'):
        if identity(root)!=plan['rootId'] or identity(unitfile)!=plan['unitId']:
            raise ValueError('部署目录或服务定义已变化')
        if identity(marker) is None:
            with marker.open('x') as out: out.write(operation)
            os.chmod(marker,0o644)
        if marker.read_text()!=operation: raise ValueError('另一操作已进入维护状态')
        live=drain_status()
        if live and (live['busyTasks'] or live['downloads']):
            if act=='uninstall': raise ValueError('仍有在途任务或下载')
            print(json.dumps(dict(plan,phase='drain',live=live)));sys.exit()
        if act=='preview':
            plan['pending']=config().get('jobs.directory','')
            last=live or runtime_info()
            data=Path(last['jobs']) if last.get('jobs') else None
            entries={}
            retained=[]
            def include(path):
                key=identity(path)
                if key: entries[str(path)]=key
            owned=False
            if data and receipt.is_file() and receipt.stat().st_uid==0:
                claim=json.loads(receipt.read_text())
                data_marker=data/'.rail-install-owner'
                owned=(data.is_absolute() and data==data.resolve() and data!=root and not root.is_relative_to(data)
                       and str(data)==claim['directory'] and identity(data)==claim['identity']
                       and identity(data_marker) and data_marker.stat().st_uid==0
                       and data_marker.read_text()==claim['owner'])
            if owned:
                if not identity(data/'tasks.sqlite') or not (data/'tasks.sqlite').is_file():
                    raise ValueError('任务库无法核验')
                with sqlite3.connect((data/'tasks.sqlite').as_uri()+'?mode=ro',uri=True) as db:
                    task_ids={row[0] for row in db.execute('SELECT id FROM tasks')}
                for item in data.iterdir():
                    if item.name in ('tasks.sqlite','tasks.sqlite-wal','tasks.sqlite-shm','service.lock',
                                     '.raw-download-directory-id','.rail-install-owner'):
                        include(item)
                    elif item.name in task_ids and re.fullmatch(r'[0-9a-f-]{36}',item.name) and item.is_dir() and not item.is_symlink():
                        for child in item.iterdir():
                            if child.name in ('task.json','result.zip','sources.json','errors.csv','index.csv','manifest.json','records.parquet') and child.is_file() and not child.is_symlink():
                                include(child)
                            else: retained.append(str(child))
                        include(item)
                    else: retained.append(str(item))
                include(data)
            else:
                retained.append(str(data) if data else plan['pending'])
            for item in root.iterdir():
                if item.name in ('config.properties','config.properties.sqlite','config.properties.sqlite-wal',
                                 'config.properties.sqlite-shm','config.properties.previous','config.example.properties',
                                 'agent.env','README.md','start.sh',unit,marker.name,receipt.name,runtime.name) or re.fullmatch(r'rail-data-agent-[0-9.]+\.jar',item.name):
                    if item.is_file() and not item.is_symlink(): include(item)
                    else: retained.append(str(item))
                elif item.name=='lib' and item.is_dir() and not item.is_symlink() and receipt.is_file():
                    for child in item.iterdir():
                        if child.is_file() and not child.is_symlink() and child.suffix=='.jar': include(child)
                        else: retained.append(str(child))
                    include(item)
                elif str(item) not in entries: retained.append(str(item))
            include(root)
            include(unitfile)
            if data and plan['pending']!=str(data): retained.append(plan['pending'])
            plan.update(phase='ready',entries=entries,retained=sorted(set(filter(None,retained))),live=live,
                        ownedJobs=str(data) if owned else None,
                        bytes=sum(Path(name).stat().st_size for name,key in entries.items() if stat.S_ISREG(key[2])))
            write_json(journal,plan)
            print(json.dumps(plan));sys.exit()
        if plan['phase']!='ready': raise ValueError('请先预览卸载范围')
        if bool(live)!=bool(plan.get('live')) or (live and (live['jobs'],live['pid'])!=(plan['live']['jobs'],plan['live']['pid'])):
            raise ValueError('生效结果目录已改变，请重新预览')
        for name,key in plan['entries'].items():
            if identity(Path(name))!=key: raise ValueError('清单内容已变化，请重新预览：'+name)
        plan['phase']='stopping'
        write_json(journal,plan)
    if plan['phase']=='stopping':
        if identity(unitfile)!=plan['unitId']: raise ValueError('服务定义已变化')
        dropin.parent.mkdir(exist_ok=True)
        condition='[Unit]\nConditionPathExists=!'+str(journal)+'\n'
        if not dropin.exists():
            with dropin.open('x') as out: out.write(condition)
        if dropin.is_symlink() or dropin.read_text()!=condition:
            raise ValueError('停用保护配置已变化')
        ctl('daemon-reload')
        ctl('disable','--now',unit)
        if prop('MainPID')!='0' or prop('ActiveState') not in ('inactive','failed'):
            raise ValueError('服务尚未停止')
        plan['phase']='deleting'
        write_json(journal,plan)
    if plan['phase']=='deleting':
        if dropin.is_symlink() or not dropin.is_file(): raise ValueError('停用保护缺失')
        if identity(unitfile) and (prop('MainPID')!='0' or prop('ActiveState') not in ('inactive','failed')):
            raise ValueError('服务重新运行，暂停卸载')
        job_lock=None
        if plan.get('ownedJobs'):
            lock_path=Path(plan['ownedJobs'])/'service.lock'
            if identity(lock_path):
                job_lock=os.open(lock_path,os.O_RDWR | os.O_NOFOLLOW)
                try: fcntl.lockf(job_lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc: raise ValueError('结果目录正在被其他进程使用') from exc
        for name,key in sorted(plan['entries'].items(),key=lambda pair: (pair[0]==str(unitfile),-len(Path(pair[0]).parts))):
            path=Path(name)
            if path!=path.resolve(): raise ValueError('路径归属已变化：'+name)
            current=identity(path)
            if current is None: continue
            if current!=key: raise ValueError('清单项已被替换：'+name)
            if stat.S_ISDIR(key[2]):
                if any(path.iterdir()):
                    if name not in plan['retained']: plan['retained'].append(name)
                else: path.rmdir()
            else: path.unlink()
        ctl('daemon-reload')
        plan['phase']='done'
        write_json(journal,plan)
    print(json.dumps(plan));sys.exit()
elif act=='finish':
    if journal.exists():
        plan=json.loads(journal.read_text())
        if plan['phase']!='done' or plan['id']!=r.get('targets') or plan['root']!=str(root):
            raise ValueError('卸载尚未完成或操作编号不同')
        condition='[Unit]\nConditionPathExists=!'+str(journal)+'\n'
        if dropin.exists():
            if dropin.is_symlink() or dropin.read_text()!=condition:
                raise ValueError('停用保护配置已变化')
            dropin.unlink()
        ctl('daemon-reload')
        journal.unlink()
    print('true');sys.exit()
result=state()
if act=='install': result['admin_token']=(root/'agent.env').read_text().strip().split('=',1)[1]
print(json.dumps(result))
'''


def operate(site, password, action, bundle=None, targets=None, initial=None):
    import paramiko
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    stage = None
    try:
        client.connect(site['host'],port=int(site['ssh_port']),username=site['user'],
                       password=password,look_for_keys=False,allow_agent=False,timeout=10,
                       banner_timeout=10,auth_timeout=10)
        if action == 'install':
            stage='/tmp/rail-agent-'+uuid.uuid4().hex+'.zip'
            with client.open_sftp() as sftp, Path(bundle).open('rb') as src, sftp.file(stage,'wx') as out:
                sftp.chmod(stage,0o600)
                import shutil
                shutil.copyfileobj(src,out)
        request=dict(directory=site['directory'],port=site['agent_port'],user=site['user'],
                     action=action,archive=stage,targets=targets,initial=initial)
        encoded=base64.b64encode(json.dumps(request).encode()).decode()
        program='python3 -c '+shlex.quote(REMOTE)+' '+shlex.quote(encoded)
        privileged=action in ('precheck','install','start','uninstall','preview','abort','finish') and site['user']!='root'
        if privileged:
            program="sudo -S -p '' -- "+program
        inp,out,err=client.exec_command(program,timeout=100)
        if privileged:
            inp.write(password+'\n')
            inp.flush()
        inp.channel.shutdown_write()
        response=out.read()
        error=err.read().decode(errors='replace')
        if out.channel.recv_exit_status():
            raise ValueError(error.strip().splitlines()[-1] if error.strip() else '远端操作失败')
        result = json.loads(response)
        if isinstance(result,dict) and action in ('check','install','start'):
            result['host_key'] = base64.b64encode(client.get_transport().get_remote_server_key().asbytes()).decode('ascii')
        return result
    finally:
        if stage:
            try:
                with client.open_sftp() as sftp: sftp.remove(stage)
            finally: client.close()
        else:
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

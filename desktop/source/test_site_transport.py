"""Regression checks for bounded SSH execution and independent output streams."""
import time
import pytest
from site_service import read_command


class Channel:
    def __init__(self, output, errors, exit_code=0):
        self.output=list(output)
        self.errors=list(errors)
        self.code=exit_code
        self.closed=False

    def recv_ready(self):
        return bool(self.output)

    def recv_stderr_ready(self):
        return bool(self.errors)

    def recv(self, size):
        return self.output.pop(0)

    def recv_stderr(self, size):
        return self.errors.pop(0)

    def exit_status_ready(self):
        return not self.output and not self.errors

    def recv_exit_status(self):
        return self.code

    def close(self):
        self.closed=True


def test_stderr_is_drained_while_stdout_waits():
    class BackpressureChannel(Channel):
        def recv_ready(self):
            return not self.errors and bool(self.output)
    channel=BackpressureChannel([b'{"ready":true}'],[b'diagnostic']*100)
    assert read_command(channel,time.monotonic()+2)==b'{"ready":true}'
    assert channel.closed and not channel.errors


def test_hung_command_deadline_closes_channel():
    class Hung(Channel):
        def exit_status_ready(self):
            return False
    channel=Hung([],[])
    with pytest.raises(TimeoutError):
        read_command(channel,time.monotonic()-.01)
    assert channel.closed


def test_remote_failure_reports_stderr():
    channel=Channel([],[b'sudo: password is incorrect'],1)
    with pytest.raises(ValueError,match='sudo'):
        read_command(channel,time.monotonic()+2)
    assert channel.closed


def test_remote_stages_are_reported_across_stderr_chunks():
    channel=Channel([b'{"ready":true}'],[b'RAIL_STA',b'GE:Java started\nRAIL_STAGE:Checking disk\n'])
    stages=[]
    assert read_command(channel,time.monotonic()+2,progress=stages.append)==b'{"ready":true}'
    assert stages==['Java started','Checking disk']


def test_java_location_ignores_login_profile_output():
    from site_service import locate_java
    channel=Channel([b'login banner\nRAIL_JAVA_PATH=/opt/java home/bin/java\n'],[])
    class Output:
        pass
    output=Output()
    output.channel=channel
    class Client:
        def exec_command(self, command, timeout):
            assert command.startswith('bash -lc ')
            return None,output,None
    assert locate_java(Client(),time.monotonic()+3)=='/opt/java home/bin/java'


def test_missing_cache_parent_reports_exact_remote_directory(tmp_path):
    from site_service import cached_manager
    class MissingHome:
        def normalize(self,path):
            return '/home/missing'
        def mkdir(self,path,mode):
            raise FileNotFoundError(2,'No such file or directory')
    with pytest.raises(OSError,match='/tmp/.rail-data-tool'):
        cached_manager(None,MissingHome(),tmp_path/'helper.jar',None,time.monotonic()+3,lambda _:None)


@pytest.mark.parametrize('action',['check','upgrade','credentials'])
def test_upload_progress_replaces_previous_percentage(tmp_path,monkeypatch,action):
    import io
    import paramiko
    import site_service
    class Transfer:
        def settimeout(self,value): pass
        def invoke_subsystem(self,name): pass
    transfer=Transfer()
    class Upload(io.BytesIO):
        def set_pipelined(self,value):
            assert value is True
    class Sftp:
        def file(self,path,mode): return Upload()
        def chmod(self,path,mode): pass
        def get_channel(self): return transfer
        def remove(self,path): pass
        def close(self): pass
    class Client:
        def load_system_host_keys(self): pass
        def get_transport(self): return self
        def open_session(self,timeout): return transfer
        def close(self): pass
    helper=tmp_path/'agent-manager.jar'
    helper.write_bytes(b'x'*200000)
    monkeypatch.setattr(paramiko,'SSHClient',Client)
    monkeypatch.setattr(paramiko,'SFTPClient',lambda channel:Sftp())
    monkeypatch.setattr(site_service,'connect_ssh',lambda *a,**k:None)
    monkeypatch.setattr(site_service,'locate_java',lambda *a:'/bin/java')
    monkeypatch.setattr(site_service.sys,'frozen',True,raising=False)
    monkeypatch.setattr(site_service.sys,'executable',str(tmp_path/'RailDataTool.exe'))
    def cache(client,sftp,helper,upload,deadline,report):
        upload(helper,'.jar')
        raise ValueError('upload completed')
    monkeypatch.setattr(site_service,'cached_manager',cache)
    progress=[]
    message='upload completed' if action in ('check','upgrade') else '管理程序尚未准备就绪'
    with pytest.raises(ValueError,match=message):
        site_service.operate({'host':'test'},'',action,progress=progress.append)
    uploads=[message for message in progress if message.startswith('上传 Java')]
    if action not in ('check','upgrade'):
        assert not uploads
        return
    assert uploads[-1]=='上传 Java 管理程序… 100%'
    assert all(message.count('…')==1 for message in uploads)


@pytest.mark.parametrize('modern',[True,False])
def test_detection_checks_hdfs_once_and_marks_success(monkeypatch,modern):
    import agent_client
    from site_service import detect
    calls=[]
    class Agent:
        def __init__(self,site,*a,**k): assert site['agent_port']=='8222'
        def configuration(self,**k):
            return {'pid':123,'agentHdfsHealth':modern,'lines':[{'id':'a'},{'id':'b'}]}
        def api(self,path,**k): calls.append((path,k));return {'ok':True}
        def close(self): pass
    monkeypatch.setattr(agent_client,'Agent',Agent)
    info=dict(installed=True,registered=True,process=True,problem=None,pid=123,directory='/data/agent',port=8099,settings={})
    health=detect({'host':'test','instance':'existing','agent_port':'8222'},'key','secret',info)
    assert health['passed']
    assert len(calls)==1 and health['checks'][-1]=='HDFS 可读'
    if modern: assert 'params' not in calls[0][1]


def test_hdfs_failure_does_not_report_test_passed(monkeypatch):
    import agent_client
    from site_service import detect
    class Agent:
        def __init__(self,*a,**k): pass
        def configuration(self,**k): return {'pid':123,'agentHdfsHealth':True,'lines':[]}
        def api(self,*a,**k): raise ValueError('HDFS permission denied')
        def close(self): pass
    monkeypatch.setattr(agent_client,'Agent',Agent)
    info=dict(installed=True,registered=True,process=True,problem=None,pid=123,directory='/data/agent',port=None)
    health=detect({'host':'test'},'key','secret',info)
    assert not health['passed']
    assert 'HDFS permission denied' in health['checks'][-1]


def test_remote_failure_keeps_first_cause_and_complete_log():
    message=b'start.sh: pipefail invalid option\n'+b'journal detail\n'*300
    with pytest.raises(ValueError) as error:
        read_command(Channel([],[message],1),time.monotonic()+2)
    assert str(error.value).startswith('start.sh: pipefail invalid option')
    assert len(str(error.value))>2000

def test_upgrade_reserves_full_restart_and_rollback_deadline_after_slow_transfer(tmp_path,monkeypatch):
    import io,json,types,paramiko,site_service
    clock=[0.0];timers=[];commands=[];reads=[]
    class Timer:
        def __init__(self, seconds, callback):self.seconds=seconds;self.cancelled=False;timers.append(self)
        def start(self):pass
        def cancel(self):self.cancelled=True
    class Transfer:
        def settimeout(self,value):pass
        def invoke_subsystem(self,name):pass
        def shutdown_write(self):pass
    channel=Transfer()
    class Upload(io.BytesIO):
        def set_pipelined(self,value):assert value is True
        def write(self,value):clock[0]+=500;return super().write(value)
    class Sftp:
        def file(self,path,mode):return Upload()
        def chmod(self,*a):pass
        def get_channel(self):return channel
        def remove(self,*a):pass
        def close(self):pass
    class Client:
        def load_system_host_keys(self):pass
        def get_transport(self):return self
        def open_session(self,timeout):return channel
        def close(self):pass
        def exec_command(self,command,timeout):
            commands.append(command)
            return types.SimpleNamespace(channel=channel),types.SimpleNamespace(channel=channel),None
        def get_remote_server_key(self):return types.SimpleNamespace(asbytes=lambda:b'test-key')
    (tmp_path/'agent-manager.jar').touch();package=tmp_path/'agent-package.zip';package.write_bytes(b'package')
    monkeypatch.setattr(site_service,'time',types.SimpleNamespace(monotonic=lambda:clock[0]))
    monkeypatch.setattr(site_service.threading,'Timer',Timer)
    monkeypatch.setattr(paramiko,'SSHClient',Client)
    monkeypatch.setattr(paramiko,'SFTPClient',lambda transfer:Sftp())
    monkeypatch.setattr(site_service,'connect_ssh',lambda *a,**kw:None)
    monkeypatch.setattr(site_service,'locate_java',lambda *a:'/bin/java')
    monkeypatch.setattr(site_service,'cached_manager',lambda *a:('/tmp/manager.jar','/tmp/manager.lock','digest'))
    monkeypatch.setattr(site_service,'read_command',lambda channel,deadline,**kw:reads.append(deadline) or b'{"deferred":false}')
    monkeypatch.setattr(site_service.sys,'frozen',True,raising=False)
    monkeypatch.setattr(site_service.sys,'executable',str(tmp_path/'RailDataTool.exe'))
    result=site_service.operate({'host':'test','user':'root','directory':'/data/agent','agent_port':'8100'},'','upgrade',bundle=package)
    assert not result['deferred'] and reads==[800]
    assert [timer.seconds for timer in timers]==[600,300]
    assert all(timer.cancelled for timer in timers)
    assert 'timeout 300s' in commands[0]

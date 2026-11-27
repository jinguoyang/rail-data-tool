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
    with pytest.raises(OSError,match='/home/missing/.rail-data-tool'):
        cached_manager(None,MissingHome(),tmp_path/'helper.jar',None,time.monotonic()+3,lambda _:None)

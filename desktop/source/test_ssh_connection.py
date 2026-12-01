from unittest.mock import Mock
import paramiko
import pytest
from ssh_connection import connect_ssh

SITE=dict(host='example.invalid',ssh_port='22',user='operator',ssh_auth='密码')


def test_retries_an_interrupted_banner_once(monkeypatch):
    monkeypatch.setattr('ssh_connection.time.sleep',lambda _:None)
    client=Mock()
    client.connect.side_effect=[paramiko.SSHException('Error reading SSH protocol banner'),None]
    connect_ssh(client,SITE,'fixture')
    assert client.connect.call_count==2
    client.close.assert_called_once()


def test_authentication_failure_is_not_retried():
    client=Mock()
    client.connect.side_effect=paramiko.AuthenticationException('Authentication failed')
    with pytest.raises(paramiko.AuthenticationException):
        connect_ssh(client,SITE,'fixture')
    assert client.connect.call_count==1


def test_repeated_banner_failure_identifies_the_endpoint(monkeypatch):
    monkeypatch.setattr('ssh_connection.time.sleep',lambda _:None)
    client=Mock()
    client.connect.side_effect=paramiko.SSHException('Error reading SSH protocol banner')
    with pytest.raises(ValueError,match='example.invalid:22'):
        connect_ssh(client,SITE,'fixture')
    assert client.connect.call_count==2


def test_retries_lost_handshake_session_once(monkeypatch):
    monkeypatch.setattr('ssh_connection.time.sleep',lambda _:None)
    client=Mock()
    client.connect.side_effect=[paramiko.SSHException('No existing session'),None]
    connect_ssh(client,SITE,'fixture')
    assert client.connect.call_count==2
    client.close.assert_called_once()


def test_repeated_lost_session_has_clear_endpoint_and_cause(monkeypatch):
    monkeypatch.setattr('ssh_connection.time.sleep',lambda _:None)
    client=Mock()
    client.connect.side_effect=paramiko.SSHException('No existing session')
    with pytest.raises(ValueError,match='example.invalid:22') as error:
        connect_ssh(client,SITE,'fixture')
    assert isinstance(error.value.__cause__,paramiko.SSHException)
    assert client.connect.call_count==2 and client.close.call_count==2


def test_unrelated_ssh_error_is_not_retried():
    client=Mock()
    client.connect.side_effect=paramiko.SSHException('Server not found in known_hosts')
    with pytest.raises(paramiko.SSHException,match='known_hosts'):
        connect_ssh(client,SITE,'fixture')
    assert client.connect.call_count==1

def test_jump_authenticates_both_hosts_and_reopens_target_channel_on_retry(monkeypatch):
    jump = dict(host='gateway.invalid', ssh_port='2200', user='jump',
                credential_key='site/jump/credential')
    target = Mock()
    target.connect.side_effect = [paramiko.SSHException('No existing session'), None]
    gateway = Mock()
    first, second = Mock(), Mock()
    open_channel = gateway.get_transport.return_value.open_channel
    open_channel.side_effect = [first, second]
    read_secret = Mock(return_value='jump-password')
    monkeypatch.setattr('ssh_connection.paramiko.SSHClient', lambda: gateway)
    monkeypatch.setattr('ssh_connection.windows_credentials.read', read_secret)
    monkeypatch.setattr('ssh_connection.time.sleep', lambda _: None)

    assert connect_ssh(target, dict(SITE, jump=jump), 'target-password') is gateway

    gateway.load_system_host_keys.assert_called_once()
    read_secret.assert_called_once_with(jump['credential_key'])
    assert gateway.connect.call_args.args == ('gateway.invalid',)
    assert gateway.connect.call_args.kwargs['password'] == 'jump-password'
    assert [inv.args[:3] for inv in open_channel.call_args_list] == [
        ('direct-tcpip', ('example.invalid', 22), ('127.0.0.1', 0)),
    ] * 2
    assert [inv.kwargs['sock'] for inv in target.connect.call_args_list] == [first, second]
    assert target.connect.call_args.kwargs['password'] == 'target-password'
    first.close.assert_called_once()
    second.close.assert_not_called()
    gateway.close.assert_not_called()


def test_jump_forward_denial_closes_gateway_and_never_logs_into_target(monkeypatch):
    jump = dict(host='gateway.invalid', ssh_port='22', user='jump')
    gateway, target = Mock(), Mock()
    gateway.get_transport.return_value.open_channel.side_effect = paramiko.ChannelException(1, 'denied')
    monkeypatch.setattr('ssh_connection.paramiko.SSHClient', lambda: gateway)

    with pytest.raises(ValueError, match='跳板机无法转发到目标 SSH'):
        connect_ssh(target, dict(SITE, jump=jump), 'target-password', jump_secret='jump-password')

    target.connect.assert_not_called()
    gateway.close.assert_called_once()

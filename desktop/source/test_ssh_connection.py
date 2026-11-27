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

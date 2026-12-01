"""Local SSH forwarding for sites that use a Windows-managed credential."""
import select
import socketserver
import threading

from windows_credentials import read
from ssh_connection import connect_ssh


class Forward:
    def __init__(self, site_key, site, secret=None, *, jump_secret=None):
        import paramiko
        self.transport = paramiko.SSHClient()
        self.transport.load_system_host_keys()
        if secret is None:
            secret = read(site_key)
        authentication = site['ssh_auth']
        key_file = site.get('identity')
        if authentication == '私钥口令' and not key_file:
            raise ValueError('使用私钥口令时请选择私钥文件')
        self.gateway = None
        try:
            self.gateway = connect_ssh(self.transport,site,secret,jump_secret=jump_secret)
            transport = self.transport.get_transport()
            transport.set_keepalive(30)
            endpoint = site['target'], int(site['agent_port'])
            class Handler(socketserver.BaseRequestHandler):
                def handle(self):
                    try:
                        remote = transport.open_channel('direct-tcpip',endpoint,self.client_address,timeout=10)
                        with remote:
                            while True:
                                ready,_,_ = select.select([self.request,remote],[],[],60)
                                for source in ready:
                                    payload = source.recv(65536)
                                    if not payload:
                                        return
                                    destination = remote if source is self.request else self.request
                                    destination.sendall(payload)
                    except (OSError,EOFError,paramiko.SSHException):
                        return
            self.server = socketserver.ThreadingTCPServer(('127.0.0.1',0),Handler)
            self.server.daemon_threads = True
            threading.Thread(target=self.server.serve_forever,daemon=True).start()
        except Exception:
            self._close_ssh()
            raise

    @property
    def port(self):
        return self.server.server_address[1]

    @property
    def active(self):
        target = self.transport.get_transport()
        if target is None or not target.is_active():
            return False
        if self.gateway is None:
            return True
        gateway = self.gateway.get_transport()
        return gateway is not None and gateway.is_active()

    def _close_ssh(self):
        try:
            self.transport.close()
        finally:
            if self.gateway is not None:
                self.gateway.close()

    def close(self):
        try:
            self._close_ssh()
        finally:
            self.server.shutdown()
            self.server.server_close()


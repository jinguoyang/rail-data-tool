"""Local SSH forwarding for sites that use a Windows-managed credential."""
import select
import socketserver
import threading

from windows_credentials import read


class Forward:
    def __init__(self, site_key, site, secret=None):
        import paramiko
        self.transport = paramiko.SSHClient()
        self.transport.load_system_host_keys()
        if secret is None:
            secret = read(site_key)
        authentication = site['ssh_auth']
        key_file = site.get('identity')
        if authentication == '私钥口令' and not key_file:
            raise ValueError('使用私钥口令时请选择私钥文件')
        try:
            self.transport.connect(site['host'],port=int(site['ssh_port']),username=site['user'],
                                   password=secret if authentication == '密码' else None,
                                   passphrase=secret if authentication == '私钥口令' else None,
                                   key_filename=key_file if authentication == '私钥口令' else None,
                                   allow_agent=False,look_for_keys=False,timeout=10,
                                   banner_timeout=10,auth_timeout=10)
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
            self.transport.close()
            raise

    @property
    def port(self):
        return self.server.server_address[1]

    @property
    def active(self):
        return self.transport.get_transport().is_active()

    def close(self):
        self.transport.close()
        self.server.shutdown()
        self.server.server_close()


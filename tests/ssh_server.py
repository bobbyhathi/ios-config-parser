"""A small SSH server on 127.0.0.1 for testing host-key checking end to end.

It accepts any user with any password, answers a shell like a Cisco prompt
(enough for netmiko), and, acting as a jumphost, forwards every
'direct-tcpip' channel to the local server given as ``forward_to`` (the
requested destination is recorded but not dialled, so tests can use
documentation addresses).
"""
import socket
import threading

import paramiko


class _Interface(paramiko.ServerInterface):
    def __init__(self, server):
        self.server = server

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        self.server.passwords.append(password)
        return paramiko.AUTH_SUCCESSFUL

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        self.server.destinations.append(destination)
        return paramiko.OPEN_SUCCEEDED

    def check_channel_pty_request(self, *args):
        return True

    def check_channel_shell_request(self, channel):
        return True


class FakeSSHServer:
    def __init__(self, host_key=None, prompt="R1#", forward_to=None):
        self.host_key = host_key or paramiko.RSAKey.generate(2048)
        self.prompt = prompt
        self.forward_to = forward_to
        self.destinations = []
        self.passwords = []
        self.transports = []
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(5)
        self.port = self._listener.getsockname()[1]
        self._running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._running = False
        self._listener.close()
        for transport in self.transports:
            transport.close()

    def _accept(self):
        while self._running:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        transport = paramiko.Transport(conn)
        self.transports.append(transport)
        transport.add_server_key(self.host_key)
        try:
            transport.start_server(server=_Interface(self))
        except (paramiko.SSHException, EOFError, OSError):
            return
        while transport.is_active():
            channel = transport.accept(0.5)
            if channel is None:
                continue
            if self.forward_to is not None and self.destinations:
                threading.Thread(target=self._bridge, args=(channel,), daemon=True).start()
            else:
                threading.Thread(target=self._shell, args=(channel,), daemon=True).start()

    def _shell(self, channel):
        """Echo what is typed and answer each line with the prompt."""
        try:
            channel.sendall(f"\r\n{self.prompt}".encode())
            while True:
                data = channel.recv(1024)
                if not data:
                    return
                channel.sendall(data.replace(b"\n", b"").replace(b"\r", b""))
                for _ in range(data.count(b"\n") or data.count(b"\r")):
                    channel.sendall(f"\r\n{self.prompt}".encode())
        except (OSError, EOFError, paramiko.SSHException):
            return

    def _bridge(self, channel):
        """Carry a forwarded channel to the server behind this one."""
        upstream = socket.create_connection(("127.0.0.1", self.forward_to.port))

        def pump(read, write):
            try:
                while True:
                    data = read(4096)
                    if not data:
                        break
                    write(data)
            except (OSError, EOFError, paramiko.SSHException):
                pass
            finally:
                for end in (channel, upstream):
                    try:
                        end.close()
                    except (OSError, EOFError, paramiko.SSHException):
                        pass
        threading.Thread(target=pump, args=(channel.recv, upstream.sendall), daemon=True).start()
        pump(upstream.recv, channel.sendall)

"""
SSH connectivity helpers: connects directly to a device, or via an
intermediate jumphost using Paramiko port-forwarding + Netmiko.

Every connection checks the far end's SSH host key (see host_keys.py): a
key that has changed since it was recorded is refused.
"""
import socket

from netmiko import ConnectHandler

from credentials import resolve
from host_keys import HostKeys


class JumphostConnector:
    def __init__(self, config_parser):
        self.parser = config_parser
        self.ssh_timeout = 30  # Increased timeout
        self.banner_timeout = 60  # Banner timeout

    def _host_keys(self):
        return HostKeys(getattr(self.parser, 'ssh_settings', None), log=self.parser.log)

    def _connect_jumphost(self, keys, jumphost_name, jumphost, timeout, banner_timeout):
        """An SSH client connected to the jumphost, its host key checked."""
        host, port = jumphost['host'], jumphost.get('port', 22)
        known = keys.is_known(host, port)
        client = keys.ssh_client()
        connect_args = {
            'hostname': host,
            'username': jumphost['username'],
            'port': port,
            'timeout': timeout,
            'banner_timeout': banner_timeout,
        }
        if 'password' in jumphost:
            connect_args['password'] = jumphost['password']
        if 'key_file' in jumphost:
            connect_args['key_filename'] = jumphost['key_file']
        try:
            client.connect(**connect_args)
        except Exception as e:
            client.close()
            explained = keys.explain(e, f"jumphost {jumphost_name}", host, port)
            if explained:
                raise explained from e
            raise
        if not known:
            keys.note_first_key(f"jumphost {jumphost_name}", host, port,
                                client.get_transport().get_remote_server_key())
        return client

    def _connect_device(self, keys, device_name, device, params):
        """A netmiko connection to the device, its host key checked."""
        host, port = device['host'], device.get('port', 22)
        known = keys.is_known(host, port)
        try:
            connection = ConnectHandler(**params, **keys.netmiko_args())
        except Exception as e:
            explained = keys.explain(e, device_name, host, port)
            if explained:
                raise explained from e
            raise
        if not known:
            keys.note_first_key(device_name, host, port,
                                connection.remote_conn_pre.get_transport().get_remote_server_key())
        return connection

    def connect_via_jumphost(self, device_name):
        """SSH to device via jumphost using Paramiko port forwarding with enhanced error handling"""
        if device_name not in self.parser.devices:
            raise ValueError(f"Device {device_name} not found")

        # Passwords marked "keychain" in devices.json are read here, when needed.
        device = resolve("device", device_name, self.parser.devices[device_name])
        jumphost_name = device.get("jumphost")

        if not jumphost_name:
            # Direct connection if no jumphost specified
            self.parser.log(f"Connecting directly to {device_name}")
            return self._direct_connect(device_name, device)

        if jumphost_name not in self.parser.jumphosts:
            raise ValueError(f"Jumphost {jumphost_name} not found")

        jumphost = resolve("jumphost", jumphost_name, self.parser.jumphosts[jumphost_name])
        self.parser.log(f"Connecting to {device_name} via jumphost {jumphost_name}")
        keys = self._host_keys()
        ssh_jump = None

        try:
            # Step 1: Connect to jumphost
            self.parser.log(f"Connecting to jumphost {jumphost_name} at {jumphost['host']}:{jumphost.get('port', 22)}")
            ssh_jump = self._connect_jumphost(keys, jumphost_name, jumphost,
                                              self.ssh_timeout, self.banner_timeout)
            self.parser.log("Successfully connected to jumphost")

            # Step 2: Open a channel from the jumphost to the device
            transport = ssh_jump.get_transport()
            dest_addr = (device['host'], device.get('port', 22))
            # Netmiko talks over the channel itself (sock=channel), so nothing
            # listens on this port: it is only the source address the jumphost
            # is told about, and two connections can share it.
            local_port = 10022

            self.parser.log(f"Opening a channel through the jumphost to {device['host']}:{device.get('port', 22)}")
            channel = transport.open_channel("direct-tcpip", dest_addr, ("127.0.0.1", local_port))

            # Step 3: Connect through the channel. 'host' and 'port' are the
            # device's real address: the channel carries the traffic, and they
            # are what its host key is recorded and checked under. (With
            # 127.0.0.1:10022, every device behind a jumphost would share one
            # known_hosts entry.)
            device_params = {
                'device_type': device['device_type'],
                'host': device['host'],
                'port': device.get('port', 22),
                'username': device['username'],
                'password': device.get('password'),
                'secret': device.get('secret'),
                'sock': channel,
                'timeout': self.ssh_timeout,
                'session_timeout': self.ssh_timeout,
                'keepalive': 30  # Send keepalive every 30 seconds
            }

            self.parser.log("Connecting to device through the jumphost")
            connection = self._connect_device(keys, device_name, device, device_params)
            self.parser.log("Successfully connected to device via jumphost")

            # Close the jumphost session with the device's, or it stays open
            # for as long as the app runs.
            device_disconnect = connection.disconnect

            def disconnect():
                try:
                    device_disconnect()
                finally:
                    ssh_jump.close()

            connection.disconnect = disconnect
            return connection

        except Exception as e:
            self.parser.log(f"Failed to connect via jumphost: {str(e)}")
            if ssh_jump is not None:
                try:
                    ssh_jump.close()
                except Exception:
                    pass
            raise

    def _direct_connect(self, device_name, device):
        """Direct connection to device with enhanced error handling"""
        try:
            self.parser.log(f"Attempting direct connection to {device['host']}:{device.get('port', 22)}")

            connect_args = {
                'device_type': device['device_type'],
                'host': device['host'],
                'port': device.get('port', 22),
                'username': device['username'],
            }

            if 'password' in device:
                connect_args['password'] = device['password']
            if 'secret' in device:
                connect_args['secret'] = device['secret']
            if 'key_file' in device:
                connect_args['use_keys'] = True
                connect_args['key_file'] = device['key_file']

            # Add additional connection parameters for better reliability
            connect_args['global_delay_factor'] = 2
            connect_args['fast_cli'] = False

            # Add keepalive to prevent connection timeout
            connect_args['keepalive'] = 30  # Send keepalive every 30 seconds
            connect_args['session_timeout'] = 3600  # 1 hour session timeout
            connect_args['timeout'] = 120  # 2 minute command timeout

            self.parser.log(f"Connection parameters: { {k: v for k, v in connect_args.items() if k not in ['password', 'secret']} }")

            connection = self._connect_device(self._host_keys(), device_name, device, connect_args)
            self.parser.log("Direct connection successful")
            return connection

        except Exception as e:
            self.parser.log(f"Direct connection failed: {str(e)}")
            raise

    def test_connection(self, device_name):
        """Test SSH connection without full configuration retrieval"""
        try:
            if device_name not in self.parser.devices:
                return False, f"Device {device_name} not found"

            device = self.parser.devices[device_name]
            jumphost_name = device.get("jumphost")

            if jumphost_name:
                if jumphost_name not in self.parser.jumphosts:
                    return False, f"Jumphost {jumphost_name} not found"

                # Log in to the jumphost (checking its host key) and log out.
                client = self._connect_jumphost(self._host_keys(), jumphost_name,
                                                resolve("jumphost", jumphost_name,
                                                        self.parser.jumphosts[jumphost_name]),
                                                timeout=10, banner_timeout=15)
                client.close()
                return True, f"Jumphost {jumphost_name} is reachable"

            # Direct: only checks that the SSH port answers.
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(10)
            result = sock.connect_ex((device['host'], device.get('port', 22)))
            sock.close()

            if result == 0:
                return True, f"Device {device_name} is reachable"
            return False, f"Device {device_name} is not reachable (port {device.get('port', 22)})"

        except Exception as e:
            return False, f"Connection test failed: {str(e)}"

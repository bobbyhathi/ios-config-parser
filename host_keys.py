"""
SSH host-key checking for the jumphost and device connections.

A host key proves the far end is the machine it was last time. Without the
check, anything in the path that answers SSH can take the connection, and
with it the passwords and the device's whole config.

Two policies, set in devices.json under "ssh": {"host_key_policy": ...}:

- "accept-new" (the default): the first connection to a host records its
  key, and is logged with its fingerprint; after that, a different key is
  refused. Like OpenSSH's StrictHostKeyChecking=accept-new.
- "strict": a host whose key is not already recorded is refused too.

Keys are read from ~/.ssh/known_hosts and from the app's own known_hosts
file (next to this file unless "known_hosts_file" says otherwise), and new
ones are written to the app's file only. Each device's key is recorded
under its real address, also when it is reached through a jumphost.
"""
import base64
import hashlib
import os

import paramiko

POLICIES = ("accept-new", "strict")
DEFAULT_KNOWN_HOSTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "known_hosts")
SYSTEM_KNOWN_HOSTS = os.path.expanduser("~/.ssh/known_hosts")


class HostKeyError(Exception):
    """A connection refused because of its host key, with what to do about it."""


def fingerprint(key):
    """The SHA256 fingerprint OpenSSH shows, e.g. 'SHA256:Vh8J...'."""
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def known_hosts_name(host, port):
    """How known_hosts names a host: 'host', or '[host]:port' off port 22."""
    return host if int(port) == 22 else f"[{host}]:{port}"


class HostKeys:
    def __init__(self, settings=None, log=print):
        settings = settings or {}
        self.policy = settings.get("host_key_policy", "accept-new")
        if self.policy not in POLICIES:
            raise ValueError(f"ssh.host_key_policy must be one of {', '.join(POLICIES)}, "
                             f"not {self.policy!r}")
        self.path = os.path.expanduser(settings.get("known_hosts_file") or DEFAULT_KNOWN_HOSTS)
        self.log = log

    # ---- setting up a connection -------------------------------------------

    def _ensure_file(self):
        """The app's known_hosts must exist for new keys to be saved to it."""
        if not os.path.exists(self.path):
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "a"):
                pass
            os.chmod(self.path, 0o600)

    def ssh_client(self):
        """A paramiko SSHClient that checks host keys (for the jumphost)."""
        self._ensure_file()
        client = paramiko.SSHClient()
        if os.path.exists(SYSTEM_KNOWN_HOSTS):
            client.load_system_host_keys(SYSTEM_KNOWN_HOSTS)
        # Loading the app's file also makes it where AutoAddPolicy saves.
        client.load_host_keys(self.path)
        client.set_missing_host_key_policy(
            paramiko.AutoAddPolicy() if self.policy == "accept-new" else paramiko.RejectPolicy())
        return client

    def netmiko_args(self):
        """ConnectHandler arguments that make netmiko check host keys the same way."""
        self._ensure_file()
        return {
            "ssh_strict": self.policy == "strict",
            "system_host_keys": os.path.exists(SYSTEM_KNOWN_HOSTS),
            "alt_host_keys": True,
            "alt_key_file": self.path,
        }

    def is_known(self, host, port):
        keys = paramiko.HostKeys()
        for path in (SYSTEM_KNOWN_HOSTS, self.path):
            if os.path.exists(path):
                keys.load(path)
        return keys.lookup(known_hosts_name(host, port)) is not None

    # ---- after connecting, or failing to -----------------------------------

    def note_first_key(self, name, host, port, key):
        """Log a key recorded on first connection, so it can be checked."""
        self.log(f"First connection to {name} ({host}:{port}): recorded its SSH host key, "
                 f"{key.get_name()} {fingerprint(key)}, in {self.path}. From now on a "
                 f"different key is refused. If you can, check this fingerprint on the "
                 f"device ('show ip ssh' / 'show crypto key mypubkey rsa').")

    def explain(self, error, name, host, port):
        """A HostKeyError for a host-key failure, or None for any other error.

        paramiko raises these directly; netmiko wraps them in a timeout
        error, so the text is what can be relied on.
        """
        text = str(error)
        entry = known_hosts_name(host, port)
        if isinstance(error, paramiko.BadHostKeyException) or "does not match" in text:
            return HostKeyError(
                f"The SSH host key of {name} ({host}:{port}) has CHANGED since it was "
                f"recorded. Someone may be intercepting the connection, or the device was "
                f"replaced or given a new key. Not connecting.\n\nIf the change is expected, "
                f"delete the line for {entry} from {self.path} (or from "
                f"{SYSTEM_KNOWN_HOSTS}) and connect again.")
        if "not found in known_hosts" in text:
            return HostKeyError(
                f"The SSH host key of {name} ({host}:{port}) is not recorded, and "
                f"host_key_policy is 'strict', so unknown hosts are refused.\n\nAdd its key "
                f"to {self.path}, or set \"ssh\": {{\"host_key_policy\": \"accept-new\"}} in "
                f"devices.json to record it on first connection.")
        return None

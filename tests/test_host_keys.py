"""SSH host-key checking, end to end, against local SSH servers.

A jumphost server forwards to a Cisco-like device server; the real paramiko
and netmiko code connects through it. Keys are recorded in a temporary
known_hosts file, and ~/.ssh/known_hosts is neither read nor written.
"""
import os

import paramiko
import pytest

import host_keys
from host_keys import HostKeyError, fingerprint
from jumphost_connector import JumphostConnector
from ssh_server import FakeSSHServer

DEVICE_ADDRESS = "192.0.2.10"   # what devices.json says; the jumphost forwards to the local server


@pytest.fixture(autouse=True)
def no_user_known_hosts(monkeypatch, tmp_path):
    monkeypatch.setattr(host_keys, "SYSTEM_KNOWN_HOSTS", str(tmp_path / "no-such-file"))


@pytest.fixture
def lab():
    device = FakeSSHServer(prompt="R1#")
    jump = FakeSSHServer(forward_to=device)
    yield jump, device
    jump.close()
    device.close()


class Inventory:
    """Stands in for the parser: devices, jumphosts, ssh settings and a log."""
    def __init__(self, jump, known_hosts, policy="accept-new"):
        self.jumphosts = {"J": {"host": "127.0.0.1", "port": jump.port, "username": "u",
                                "password": "p"}}
        self.devices = {"R1": {"host": DEVICE_ADDRESS, "port": 22, "device_type": "cisco_ios",
                               "username": "u", "password": "p", "jumphost": "J"}}
        self.ssh_settings = {"host_key_policy": policy, "known_hosts_file": str(known_hosts)}
        self.messages = []

    def log(self, message):
        self.messages.append(message)


def test_a_keychain_password_is_used_to_log_in(lab, tmp_path, monkeypatch):
    import credentials
    monkeypatch.setattr(credentials, "_get", lambda kind, name, field:
                        "p" if (kind, name, field) == ("jumphost", "J", "password") else None)
    jump, _ = lab
    inventory = Inventory(jump, tmp_path / "known_hosts")
    inventory.jumphosts["J"]["password"] = "keychain"
    _connect(inventory)
    assert jump.passwords == ["p"]


def _connect(inventory):
    connection = JumphostConnector(inventory).connect_via_jumphost("R1")
    connection.disconnect()


def test_first_connection_records_both_keys_under_their_real_addresses(lab, tmp_path):
    jump, device = lab
    known_hosts = tmp_path / "known_hosts"
    inventory = Inventory(jump, known_hosts)
    _connect(inventory)

    keys = paramiko.HostKeys(str(known_hosts))
    assert keys.lookup(f"[127.0.0.1]:{jump.port}") is not None
    # The device's key is under the address in devices.json, not 127.0.0.1:10022.
    recorded = keys.lookup(DEVICE_ADDRESS)
    assert recorded is not None
    assert fingerprint(list(recorded.values())[0]) == fingerprint(device.host_key)
    assert any(f"First connection to R1 ({DEVICE_ADDRESS}:22)" in m and fingerprint(device.host_key) in m
               for m in inventory.messages)


def test_a_known_key_connects_quietly(lab, tmp_path):
    jump, _ = lab
    inventory = Inventory(jump, tmp_path / "known_hosts")
    _connect(inventory)
    inventory.messages.clear()
    _connect(inventory)
    assert not any("First connection" in m for m in inventory.messages)


def test_a_changed_device_key_is_refused(lab, tmp_path):
    jump, device = lab
    known_hosts = tmp_path / "known_hosts"
    _connect(Inventory(jump, known_hosts))

    impostor = FakeSSHServer(prompt="R1#")          # same address, different key
    jump.forward_to = impostor
    with pytest.raises(HostKeyError, match=f"host key of R1 \\({DEVICE_ADDRESS}:22\\) has CHANGED"):
        _connect(Inventory(jump, known_hosts))
    impostor.close()


def test_a_changed_jumphost_key_is_refused(lab, tmp_path):
    jump, device = lab
    known_hosts = tmp_path / "known_hosts"
    _connect(Inventory(jump, known_hosts))

    impostor = FakeSSHServer(forward_to=device)
    impostor_inventory = Inventory(impostor, known_hosts)
    # Same address as the recorded jumphost: rewrite the port to the impostor's.
    text = known_hosts.read_text().replace(f"[127.0.0.1]:{jump.port}", f"[127.0.0.1]:{impostor.port}")
    known_hosts.write_text(text)
    with pytest.raises(HostKeyError, match="jumphost J .* has CHANGED"):
        _connect(impostor_inventory)
    assert impostor.destinations == []     # never got as far as asking for the device
    impostor.close()


def test_strict_refuses_a_host_not_yet_recorded(lab, tmp_path):
    jump, _ = lab
    inventory = Inventory(jump, tmp_path / "known_hosts", policy="strict")
    with pytest.raises(HostKeyError, match="not recorded, and host_key_policy is 'strict'"):
        _connect(inventory)


def test_strict_connects_once_keys_are_recorded(lab, tmp_path):
    jump, _ = lab
    known_hosts = tmp_path / "known_hosts"
    _connect(Inventory(jump, known_hosts))                       # records them
    _connect(Inventory(jump, known_hosts, policy="strict"))      # now accepted


def test_disconnecting_the_device_closes_the_jumphost_session(lab, tmp_path):
    jump, _ = lab
    connection = JumphostConnector(Inventory(jump, tmp_path / "known_hosts")).connect_via_jumphost("R1")
    assert connection.find_prompt() == "R1#"
    connection.disconnect()
    for transport in jump.transports:
        transport.join(5)
    assert not any(t.is_active() for t in jump.transports)


def test_new_keys_go_to_the_apps_file_only(lab, tmp_path):
    jump, _ = lab
    known_hosts = tmp_path / "known_hosts"
    _connect(Inventory(jump, known_hosts))
    assert oct(os.stat(known_hosts).st_mode & 0o777) == "0o600"
    assert not os.path.exists(host_keys.SYSTEM_KNOWN_HOSTS)


def test_an_unknown_policy_is_refused():
    with pytest.raises(ValueError, match="host_key_policy"):
        host_keys.HostKeys({"host_key_policy": "yes"})

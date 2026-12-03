"""Passwords in the keychain. An in-memory keyring stands in for the real
one, so these tests never touch the Mac's Keychain."""
import json
import os

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

import credentials
from credentials import CredentialError, migrate, resolve


class MemoryKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.items = {}

    def get_password(self, service, username):
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        if self.items.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


@pytest.fixture(autouse=True)
def memory_keyring():
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


INVENTORY = {
    "ssh": {"host_key_policy": "accept-new"},
    "jumphosts": {"J": {"host": "198.51.100.1", "username": "u", "password": "jump-pw"}},
    "devices": {
        "R1": {"host": "192.0.2.1", "username": "u", "password": "r1-pw", "secret": "r1-en",
               "device_type": "cisco_ios", "jumphost": "J"},
        "R2": {"host": "192.0.2.2", "username": "u", "key_file": "~/.ssh/id", "device_type": "cisco_ios"},
    },
}


@pytest.fixture
def devices_json(tmp_path):
    path = tmp_path / "devices.json"
    path.write_text(json.dumps(INVENTORY))
    os.chmod(path, 0o600)
    return path


def test_migrate_moves_every_plaintext_value(devices_json, memory_keyring):
    lines = []
    assert migrate(str(devices_json), out=lines.append) == 3
    after = json.loads(devices_json.read_text())
    assert after["devices"]["R1"]["password"] == "keychain"
    assert after["devices"]["R1"]["secret"] == "keychain"
    assert after["jumphosts"]["J"]["password"] == "keychain"
    assert "password" not in after["devices"]["R2"]
    assert after["ssh"] == INVENTORY["ssh"]                      # the rest is kept
    assert memory_keyring.items[("ios-config-parser", "device/R1/secret")] == "r1-en"
    # Values never appear in the output, and the file keeps its permissions.
    assert not any(v in "\n".join(lines) for v in ("r1-pw", "r1-en", "jump-pw"))
    assert oct(os.stat(devices_json).st_mode & 0o777) == "0o600"
    assert migrate(str(devices_json), out=lines.append) == 0     # nothing left to move


def test_migrate_leaves_the_file_alone_if_the_keychain_fails(devices_json, memory_keyring, monkeypatch):
    before = devices_json.read_text()
    monkeypatch.setattr(memory_keyring, "get_password", lambda *a: "something else")
    with pytest.raises(CredentialError, match="was not changed"):
        migrate(str(devices_json), out=lambda m: None)
    assert devices_json.read_text() == before
    assert [p.name for p in devices_json.parent.iterdir()] == ["devices.json"]   # no temp file left


def test_resolve_reads_the_keychain(devices_json):
    migrate(str(devices_json), out=lambda m: None)
    entry = json.loads(devices_json.read_text())["devices"]["R1"]
    resolved = resolve("device", "R1", entry)
    assert (resolved["password"], resolved["secret"]) == ("r1-pw", "r1-en")
    assert entry["password"] == "keychain"                       # the inventory is not changed


def test_a_missing_keychain_entry_says_how_to_add_it():
    with pytest.raises(CredentialError, match="credentials.py set device R9 password"):
        resolve("device", "R9", {"host": "192.0.2.9", "password": "keychain"})


def test_plaintext_still_works_and_key_logins_need_nothing():
    assert resolve("device", "R1", {"password": "pw"})["password"] == "pw"
    assert "password" not in resolve("device", "R2", {"key_file": "~/.ssh/id"})


def test_a_field_left_out_is_found_in_the_keychain(memory_keyring):
    memory_keyring.set_password("ios-config-parser", "jumphost/J/password", "pw")
    assert resolve("jumphost", "J", {"host": "198.51.100.1"})["password"] == "pw"


def test_startup_warns_about_plaintext():
    assert "3 passwords in plain text" in credentials.plaintext_warning(INVENTORY)
    assert credentials.plaintext_warning({"devices": {"R": {"password": "keychain"}}}) is None


def test_status_never_shows_values(devices_json, capsys):
    credentials.status(str(devices_json))
    shown = capsys.readouterr().out
    assert "device R1: password: PLAIN TEXT, secret: PLAIN TEXT" in shown
    assert "device R2: SSH key file" in shown
    assert "r1-pw" not in shown


def test_command_line_set_and_delete(monkeypatch, memory_keyring, capsys):
    monkeypatch.setattr(credentials.getpass, "getpass", lambda prompt: "typed")
    assert credentials.main(["set", "device", "R1", "secret"]) == 0
    assert memory_keyring.items[("ios-config-parser", "device/R1/secret")] == "typed"
    assert credentials.main(["delete", "device", "R1", "secret"]) == 0
    assert credentials.main(["delete", "device", "R1", "secret"]) == 1
    assert "typed" not in capsys.readouterr().out

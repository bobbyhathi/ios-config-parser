"""Connect, Get Config and Disconnect as separate steps; a config file that
loads when chosen; and the source remembered in settings.json. Devices are
stand-ins: nothing here opens a real SSH session.
"""
import json
import time

import pytest

from host_keys import HostKeyError


class FakeSession:
    """Stands in for a netmiko connection."""
    def __init__(self, name, config="hostname R1\n", fail_commands=False):
        self.name = name
        self.config = config
        self.fail_commands = fail_commands
        self.closed = False
        self.commands = []

    def is_alive(self):
        return not self.closed

    def send_command(self, command, **kwargs):
        if self.fail_commands:
            raise OSError("Socket is closed")
        self.commands.append(command)
        return self.config if command == "show running-config" else ""

    def disconnect(self):
        self.closed = True


@pytest.fixture
def engine(parse, monkeypatch):
    """A parser whose connect_via_jumphost hands out FakeSessions."""
    parser = parse("vrf definition RED\n")
    parser.RETRY_DELAY = 0
    parser.opened = []
    parser.connect_error = None

    def connect(device_name):
        if parser.connect_error:
            raise parser.connect_error
        session = FakeSession(device_name)
        parser.opened.append(session)
        return session
    monkeypatch.setattr(parser, "connect_via_jumphost", connect)
    return parser


# ---- the engine ----------------------------------------------------------

def test_connect_opens_one_session_and_reuses_it(engine):
    first = engine.connect("R1")
    assert engine.connect("R1") is first
    assert engine.is_connected("R1") and not engine.is_connected("R2")
    assert len(engine.opened) == 1 and first.commands == []   # connecting fetches nothing


def test_connecting_to_another_device_closes_the_first(engine):
    first = engine.connect("R1")
    engine.connect("R2")
    assert first.closed and engine.current_device == "R2"


def test_disconnect_closes_the_session(engine):
    session = engine.connect("R1")
    engine.disconnect()
    assert session.closed and not engine.is_connected()


def test_get_config_uses_the_open_session(engine):
    session = engine.connect("R1")
    assert engine.fetch_live_config("R1") == ["hostname R1"]
    assert len(engine.opened) == 1 and "show running-config" in session.commands


def test_get_config_connects_first_when_needed(engine):
    assert engine.fetch_live_config("R1") == ["hostname R1"]
    assert engine.is_connected("R1")


def test_a_timed_out_session_is_replaced_once(engine):
    stale = engine.connect("R1")
    stale.fail_commands = True                    # the session died since Connect
    assert engine.fetch_live_config("R1") == ["hostname R1"]
    assert stale.closed and len(engine.opened) == 2


def test_a_refused_host_key_is_not_retried(engine):
    engine.connect_error = HostKeyError("The SSH host key of R1 has CHANGED")
    assert engine.connect("R1") is None
    assert "CHANGED" in engine.last_connect_error
    assert engine.opened == []


def test_other_failures_are_retried(engine):
    engine.connect_error = TimeoutError("timed out")
    assert engine.connect("R1") is None
    assert "timed out" in engine.last_connect_error


# ---- the window ----------------------------------------------------------

@pytest.fixture
def window(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    monkeypatch.chdir(tmp_path)              # no devices.json here: no real inventory is read
    import settings
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    import ui
    app = ui.RouterConfigParserUI(root)
    app._ensure_parser_exists()
    app.parser.devices = {"R1": {"host": "192.0.2.1", "jumphost": "jump-1"}, "R2": {"host": "192.0.2.2"}}
    app.device_combo["values"] = ["R1", "R2"]
    app.selected_device.set("R1")
    app.parser.RETRY_DELAY = 0
    app.parser.connect_via_jumphost = lambda name: FakeSession(name, config="vrf definition RED\n!\n")
    app._connection_changed()
    yield app
    try:
        root.destroy()
    except tk.TclError:
        pass


def _pump(app, until, timeout=5):
    deadline = time.time() + timeout
    while not until():
        assert time.time() < deadline, "timed out"
        app.root.update()
        time.sleep(0.01)


def test_connect_then_disconnect(window):
    assert window.connect_button["text"] == "Connect"
    assert "Not connected" in window.status_label["text"]
    window.toggle_connection()
    _pump(window, lambda: window.connect_button["text"] == "Disconnect" and not window._device_busy)
    assert window.status_label["text"].startswith("Connected to R1 via jump-1")
    assert window.vrf_combo["values"] == ""              # connecting loads no config
    window.toggle_connection()
    _pump(window, lambda: window.connect_button["text"] == "Connect" and not window._device_busy)
    assert not window.parser.is_connected()


def test_selecting_another_device_offers_connect(window):
    window.toggle_connection()
    _pump(window, lambda: window.parser.is_connected("R1") and not window._device_busy)
    window.selected_device.set("R2")
    window._connection_changed()
    assert window.connect_button["text"] == "Connect"    # to R2, closing R1's session


def test_get_config_fills_the_vrf_list(window):
    window.get_config()
    _pump(window, lambda: "RED" in window.vrf_combo["values"] and not window._device_busy)
    assert window.connect_button["text"] == "Disconnect"
    assert "config from R1, fetched" in window.status_label["text"]
    assert window._current_device_name() == "R1"


def test_buttons_follow_the_source(window):
    assert str(window.get_config_button["state"]) == "normal"
    assert str(window.reload_file_btn["state"]) == "disabled"
    window.input_source.set("file")
    assert str(window.get_config_button["state"]) == "disabled"
    assert str(window.connect_button["state"]) == "disabled"      # nothing to disconnect


def test_choosing_a_file_loads_it_and_remembers_it(window, sample_config, tmp_path):
    path = tmp_path / "backup.txt"
    path.write_text(sample_config)
    window.input_file.set(str(path))
    window.input_source.set("file")
    _pump(window, lambda: len(window.vrf_combo["values"]) == 3)
    assert "config from backup.txt, loaded" in window.status_label["text"]
    assert window._current_device_name() == "backup"
    saved = json.loads((tmp_path / "settings.json").read_text())
    assert saved["input_source"] == "file" and saved["input_file"] == str(path)


def test_settings_launch_keeps_the_source(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    import settings
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"enabled_tabs": [], "input_source": "file",
                                "input_file": "/backups/r1.txt", "config_file": "devices.json"}))
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(path))
    from settings_window import SettingsWindow
    window = SettingsWindow(root)
    window.config_file.set("/inventories/lab.json")
    window._launch()
    saved = json.loads(path.read_text())
    assert saved["config_file"] == "/inventories/lab.json"
    assert saved["input_source"] == "file" and saved["input_file"] == "/backups/r1.txt"


def test_switching_back_to_a_loaded_file_does_not_reload_it(window, sample_config, tmp_path):
    path = tmp_path / "backup.txt"
    path.write_text(sample_config)
    window.input_file.set(str(path))
    window.input_source.set("file")
    _pump(window, lambda: len(window.vrf_combo["values"]) == 3)
    loads = []
    window.load_config_file = lambda: loads.append(1)
    window.input_source.set("device")
    window.input_source.set("file")
    assert loads == []


def test_connect_get_config_disconnect_through_a_real_jumphost(tmp_path, monkeypatch):
    """The real paramiko and netmiko code, against local SSH servers: one
    jumphost login serves Connect and Get Config, and Disconnect ends it."""
    import host_keys
    from router_config_parser import RouterConfigParser
    from ssh_server import FakeSSHServer
    monkeypatch.setattr(host_keys, "SYSTEM_KNOWN_HOSTS", str(tmp_path / "no-such-file"))
    device = FakeSSHServer(prompt="R1#")
    jump = FakeSSHServer(forward_to=device)
    try:
        inventory = tmp_path / "devices.json"
        inventory.write_text(json.dumps({
            "ssh": {"known_hosts_file": str(tmp_path / "known_hosts")},
            "jumphosts": {"J": {"host": "127.0.0.1", "port": jump.port, "username": "u", "password": "p"}},
            "devices": {"R1": {"host": "192.0.2.10", "port": 22, "device_type": "cisco_ios",
                               "username": "u", "password": "p", "jumphost": "J"}},
        }))
        parser = RouterConfigParser(config_file=str(inventory), output_dir=str(tmp_path / "out"),
                                    gui_callback=lambda message: None)
        session = parser.connect("R1")
        assert session is not None and parser.is_connected("R1")
        assert parser.fetch_live_config("R1") is not None
        assert parser.current_connection is session and len(jump.passwords) == 1
        parser.disconnect()
        assert not parser.is_connected()
        deadline = time.time() + 5
        while any(t.is_active() for t in jump.transports):
            assert time.time() < deadline, "the jumphost session stayed open"
            time.sleep(0.05)
    finally:
        jump.close()
        device.close()

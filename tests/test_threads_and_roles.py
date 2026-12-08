"""Site role, session matching, the jumphost session, and work done off the
Tk thread. Fixtures are synthetic.
"""
import threading
import time

import pytest

from multi_device_vrf_analysis_tab import session_state, tunnel_number

ROLE = """
vrf definition GREEN
 rd 65000:3
!
router bgp 65000
 address-family ipv4 vrf GREEN
  neighbor 192.0.2.2 route-map RM-OUT out
 exit-address-family
!
route-map RM-OUT permit 10
 set community {community}
!
"""


@pytest.mark.parametrize("community, role", [
    ("65000:6300", "Primary"),
    ("65000:6300 additive", "Primary"),
    ("65000:6200", "Secondary"),
    ("65000:63000", "Unknown"),   # used to count as Primary
    ("6300:100", "Unknown"),
    ("65000:16200", "Unknown"),
])
def test_site_role_needs_the_exact_community(parse, community, role):
    parser = parse(ROLE.format(community=community))
    assert parser.config_parser.vrfs["GREEN"]["site_role"] == role


def test_tunnel_numbers_match_exactly():
    assert tunnel_number("Tu1") == "1" and tunnel_number("Tunnel10") == "10"
    assert tunnel_number("Tu1") != tunnel_number("Tu10")
    assert tunnel_number("Gi0/1") is None


@pytest.mark.parametrize("status, state", [
    ("UA", "UP"), ("UP-ACTIVE", "UP"), ("D", "DOWN"),
    ("DOWN-NEGOTIATING", "DOWN"),   # used to count as up: it contains a U
    ("", None),
])
def test_session_state(status, state):
    assert session_state(status) == state


def test_status_refresh_holds_the_connection(parse, monkeypatch):
    parser = parse("vrf definition RED\n")
    seen = {}

    def refresh():
        other = threading.Thread(
            target=lambda: seen.setdefault("free", parser.connection_lock.acquire(blocking=False)))
        other.start()
        other.join()
        return True
    monkeypatch.setattr(parser, "_refresh_status_data", refresh)
    parser.current_connection = object()
    assert parser.refresh_status_data()
    assert seen["free"] is False


# ---- the Tk window -------------------------------------------------------

@pytest.fixture
def app(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    monkeypatch.chdir(tmp_path)        # no devices.json here: no real inventory is read
    import settings
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    import ui
    window = ui.RouterConfigParserUI(root)
    yield window
    try:
        root.destroy()
    except tk.TclError:
        pass                            # the test closed it already


def _pump(app, until, timeout=5):
    """Run the Tk loop until a condition holds."""
    deadline = time.time() + timeout
    while not until():
        assert time.time() < deadline, "timed out"
        app.root.update()
        time.sleep(0.01)


def test_log_from_a_thread_waits_for_the_tk_thread(app):
    worker = threading.Thread(target=app.log_message, args=("from a worker",))
    worker.start()
    worker.join()
    assert "from a worker" not in app.log_text.get("1.0", "end")
    _pump(app, lambda: "from a worker" in app.log_text.get("1.0", "end"))


def test_loading_a_file_in_the_background_fills_the_vrf_list(app, sample_config, tmp_path):
    path = tmp_path / "router.cfg"
    path.write_text(sample_config)
    app.input_file.set(str(path))
    app.input_source.set("file")       # switching to a chosen file loads it
    _pump(app, lambda: len(app.vrf_combo['values']) == 3)
    assert app.selected_vrf.get() == "Mgmt-intf"


def test_multi_device_refresh_runs_in_the_background(app):
    from multi_device_vrf_analysis_tab import SimpleMultiDeviceAnalysis

    class Connection:
        def send_command(self, command, **kwargs):
            assert threading.current_thread() is not threading.main_thread()
            return ("Peer  I/F  Username  Group/Phase1_id  Uptime  Status\n"
                    "198.51.100.1  Tu1  -  -  01:00:00  UA\n"
                    "198.51.100.2  Tu10  -  -  00:00:00  DOWN-NEGOTIATING\n")

    tab = SimpleMultiDeviceAnalysis(app)
    tab.create_multi_device_tab()
    tab.device_connections = {"R1": Connection()}
    tab.refresh_vpn_status()
    _pump(app, lambda: tab._busy is None)
    rows = [tab.connected_tree.item(i)["values"] for i in tab.connected_tree.get_children()]
    assert rows == [["R1", "-", "-", 1, 1]]


def test_closing_the_window_cancels_the_ui_timer(app):
    """A timer left behind fires into a deleted callback after the window
    closes ('invalid command name ..._drain_ui_queue' on the terminal)."""
    app.root.update()
    assert app.root.tk.call("after", "info")
    app.root.destroy()
    assert not app.root.tk.call("after", "info")


def test_closing_the_window_from_a_queued_update(app):
    """Settings > Change Settings run via on_ui closes the window mid-drain."""
    app.root.update()
    app._ui_queue.put((app.root.destroy, (), {}))
    app._drain_ui_queue()
    assert not app.root.tk.call("after", "info")

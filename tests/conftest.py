import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

# The parsing engine imports the SSH modules but the tests never connect.
# Stand them in only where netmiko/paramiko are not installed.
for name in ("netmiko", "paramiko"):
    try:
        __import__(name)
    except ImportError:
        stub = types.ModuleType(name)
        stub.ConnectHandler = stub.SSHClient = stub.AutoAddPolicy = object
        sys.modules[name] = stub

import pytest  # noqa: E402

from router_config_parser import RouterConfigParser  # noqa: E402


@pytest.fixture
def parse(tmp_path):
    """Parse a config given as text; returns the parser."""
    def _parse(config, preview_only=True):
        parser = RouterConfigParser(config_file=str(tmp_path / "none.json"),
                                    output_dir=str(tmp_path / "out"),
                                    gui_callback=lambda message: None)
        ok, _ = parser.parse_configuration([l + "\n" for l in config.strip("\n").splitlines()],
                                           preview_only=preview_only, device_name="TEST")
        assert ok
        return parser
    return _parse


@pytest.fixture
def sample_config():
    return (ROOT / "sample_configs" / "sample-edge-router-config.txt").read_text()

"""Secrets never reach an output; a failed parse says why.

Fixtures are synthetic: placeholder secrets and documentation-range addresses.
"""
import json
import os

SECRET_CONFIG = """
! Last configuration change at 09:00:00 GMT Thu Jan 1 2026 by demo-admin
enable secret 9 SECRET-ENABLE
username demo privilege 15 secret 9 SECRET-USER
vrf definition RED
 rd 65000:1
!
crypto ikev2 keyring KR-RED
 peer P
  address 198.51.100.1
  pre-shared-key local SECRET-PSK-LOCAL
  pre-shared-key remote SECRET-PSK-REMOTE
!
crypto ikev2 profile PROF-RED
 keyring local KR-RED
!
crypto ipsec profile IPSEC-RED
 set ikev2-profile PROF-RED
!
interface Tunnel1
 vrf forwarding RED
 tunnel protection ipsec profile IPSEC-RED
!
router bgp 65000
 address-family ipv4 vrf RED
  neighbor 192.0.2.2 password 7 SECRET-BGP
 exit-address-family
"""


def _all_output_text(parser):
    texts = [parser.generate_vrf_json("RED"), "\n".join(parser.get_vrf_config("RED")),
             json.dumps(parser.config_parser.vrfs["RED"], default=list)]
    for root, _, names in os.walk(parser.OUTPUT_DIR):
        texts += [open(os.path.join(root, n)).read() for n in names]
    return texts


def test_no_secret_reaches_any_output(parse):
    parser = parse(SECRET_CONFIG, preview_only=False)
    parser.debug_mode = True            # the debug dump is written too
    parser.parse_configuration([l + "\n" for l in SECRET_CONFIG.splitlines()],
                               preview_only=False, device_name="TEST")
    texts = _all_output_text(parser)
    assert not any("SECRET-" in t for t in texts)
    assert os.path.exists(os.path.join(parser.OUTPUT_DIR, "debug_config.txt"))
    assert len(parser.redactions) == SECRET_CONFIG.count("SECRET-")


def test_output_file_says_secrets_were_removed(parse):
    parser = parse(SECRET_CONFIG, preview_only=False)
    path = next(os.path.join(r, n) for r, _, ns in os.walk(parser.OUTPUT_DIR) for n in ns
                if "RED" in n)
    text = open(path).read()
    assert "replace each <REMOVED>" in text
    assert "  pre-shared-key local <REMOVED>" in text


def test_secrets_kept_when_asked(parse):
    parser = parse(SECRET_CONFIG)
    parser.redact = False
    parser.parse_configuration([l + "\n" for l in SECRET_CONFIG.splitlines()], preview_only=True)
    assert "SECRET-PSK-LOCAL" in "\n".join(parser.get_vrf_config("RED"))
    assert parser.redactions == []


def test_failed_parse_keeps_the_reason(parse, tmp_path):
    parser = parse("vrf definition RED\n")
    ok, vrfs = parser.parse_configuration(str(tmp_path / "missing.cfg"))
    assert (ok, vrfs) == (False, [])
    assert parser.last_error.startswith("FileNotFoundError")


def test_unknown_selected_vrf_is_a_failure_not_a_success(parse):
    parser = parse("vrf definition RED\n rd 65000:1\n")
    ok, _ = parser.parse_configuration(["vrf definition RED\n", " rd 65000:1\n"],
                                       selected_vrf="NOPE", device_name="TEST")
    assert not ok
    assert "VRF NOPE not found" in parser.last_error


def test_a_good_parse_clears_the_last_error(parse, tmp_path):
    parser = parse("vrf definition RED\n")
    parser.parse_configuration(str(tmp_path / "missing.cfg"))
    ok, _ = parser.parse_configuration(["vrf definition RED\n"], preview_only=True)
    assert ok and parser.last_error is None

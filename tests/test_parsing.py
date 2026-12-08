"""The parser's per-VRF data, now built from iosstd's slices.

Each test here was a bug in the parser's own slicing code. Fixtures are
synthetic: fictional names and documentation-range addresses.
"""
import os


def test_output_file_keeps_the_routers_own_indentation(parse, sample_config):
    parser = parse(sample_config, preview_only=False)
    out = parser.OUTPUT_DIR
    path = next(os.path.join(r, n) for r, _, ns in os.walk(out) for n in ns
                if "PARTNER-VPN-CONTOSO" in n)
    text = open(path).read()
    # Blocks used to be nested inside the block before them.
    assert "\ninterface Tunnel100\n description" in text
    assert "\nroute-map RM-CONTOSO-OUT permit 10\n description" in text
    assert "\ncrypto ikev2 keyring CONTOSO-KEYRING\n peer CONTOSO-PEER\n  address 198.51.100.2" in text


def test_preview_lines_are_the_routers_lines(parse, sample_config):
    parser = parse(sample_config)
    lines = parser.get_vrf_config("PARTNER-VPN-CONTOSO")
    assert " address-family ipv4 vrf PARTNER-VPN-CONTOSO" in lines
    assert "  neighbor 192.0.2.2 remote-as 64550" in lines


def test_other_address_families_stay_out_of_a_vrf(parse):
    parser = parse("""
vrf definition RED
 rd 65000:1
!
vrf definition BLUE
 rd 65000:2
!
router bgp 65000.10
 address-family ipv4 vrf RED
  neighbor 192.0.2.2 remote-as 64500
 exit-address-family
 !
 address-family ipv6 vrf BLUE
  neighbor 2001:db8::2 remote-as 64501
 exit-address-family
 !
 address-family vpnv4
  neighbor 198.51.100.9 activate
 exit-address-family
""")
    red = parser.config_parser.vrfs["RED"]
    assert [l.strip() for l in red["bgp"]] == [
        "router bgp 65000.10", "address-family ipv4 vrf RED",
        "neighbor 192.0.2.2 remote-as 64500", "exit-address-family"]
    assert red["asn"] == "65000.10"
    assert "neighbor 2001:db8::2 remote-as 64501" in "\n".join(parser.config_parser.vrfs["BLUE"]["bgp"])


def test_every_prefix_list_a_vrf_uses_is_found(parse):
    parser = parse("""
vrf definition RED
 rd 65000:1
!
router bgp 65000
 address-family ipv4 vrf RED
  neighbor 192.0.2.2 route-map RM-IN in
  neighbor 192.0.2.2 prefix-list PL-DIRECT in
 exit-address-family
!
route-map RM-IN permit 10
 match ip address prefix-list PL-A PL-B
!
ip prefix-list PL-A seq 5 permit 192.0.2.0/24
ip prefix-list PL-B seq 5 permit 198.51.100.0/24
ip prefix-list PL-DIRECT seq 5 permit 203.0.113.0/24
""")
    assert parser.config_parser.vrfs["RED"]["prefix_lists"] == {"PL-A", "PL-B", "PL-DIRECT"}


def test_every_nat_pool_and_rule_is_kept(parse):
    parser = parse("""
vrf definition RED
 rd 65000:1
!
ip nat pool POOL-1 198.51.100.1 198.51.100.1 netmask 255.255.255.252
ip nat pool POOL-2 198.51.100.5 198.51.100.5 netmask 255.255.255.252
ip nat inside source list ACL-1 pool POOL-1 vrf RED overload
ip nat inside source list ACL-2 pool POOL-2 vrf RED overload
ip nat inside source list ACL-3 interface GigabitEthernet0/0 vrf RED overload
""")
    red = parser.config_parser.vrfs["RED"]
    assert len(red["nat_pool"]) == 2
    assert len(red["nat_inside_dynamic"]) == 3


def test_a_vrf_does_not_take_crypto_of_a_vrf_whose_name_it_prefixes(parse):
    parser = parse("""
vrf definition INET
 rd 65000:5
!
vrf definition INET-BACKUP
 rd 65000:6
!
crypto ikev2 keyring KR-BACKUP
 peer P
  address 198.51.100.20
!
crypto ikev2 profile PROF-BACKUP
 match fvrf INET-BACKUP
 keyring local KR-BACKUP
!
""")
    inet = parser.config_parser.vrfs["INET"]["ikev2"]
    backup = parser.config_parser.vrfs["INET-BACKUP"]["ikev2"]
    assert not inet["profile"] and not inet["keyring"]
    assert backup["profile"][0][0] == "crypto ikev2 profile PROF-BACKUP"
    assert backup["keyring"][0][0] == "crypto ikev2 keyring KR-BACKUP"


def test_sla_behind_a_tracked_route_is_carried(parse, sample_config):
    contoso = parse(sample_config).config_parser.vrfs["PARTNER-VPN-CONTOSO"]
    assert [b[0] for b in contoso["tracking"]] == ["track 100 ip sla 100 reachability"]
    assert [b[0] for b in contoso["ip_sla"]] == ["ip sla 100", "ip sla schedule 100 life forever start-time now"]


def test_shared_objects_are_reported(parse, sample_config):
    shared = {(s.kind, s.name) for s in parse(sample_config).shared_objects}
    assert ("IKEv2 Policy", "10") in shared


def test_standard_acl_named_by_nat_is_carried(parse):
    parser = parse("""
vrf definition RED
 rd 65000:1
!
ip access-list standard ACL-RED-NAT
 10 permit 192.0.2.0 0.0.0.255
!
ip nat inside source list ACL-RED-NAT interface GigabitEthernet0/0 vrf RED overload
""")
    assert list(parser.config_parser.vrfs["RED"]["acls"]) == ["ACL-RED-NAT"]


def test_summaries_and_troubleshooting_still_work(parse, sample_config):
    parser = parse(sample_config)
    summaries = {s["vrf_name"]: s for s in parser.get_vrf_summaries()}
    assert summaries["PARTNER-VPN-CONTOSO"]["tunnel_interfaces"] == 1
    assert summaries["PARTNER-VPN-CONTOSO"]["bgp_configured"]
    commands = parser.generate_troubleshooting_commands("PARTNER-VPN-CONTOSO")
    assert "show ip bgp vpnv4 vrf PARTNER-VPN-CONTOSO neighbors 192.0.2.2 advertised-routes" in commands
    assert "show crypto ipsec sa peer 198.51.100.2" in commands


def test_a_failed_connection_retries_instead_of_crashing(parse, monkeypatch):
    parser = parse("vrf definition RED\n")
    parser.devices = {"R1": {"host": "192.0.2.1"}}
    pauses = []
    monkeypatch.setattr("router_config_parser.time.sleep", pauses.append)
    def refuse(name):
        raise ConnectionError("refused")
    parser.connect_via_jumphost = refuse
    assert parser.fetch_live_config("R1") is None
    assert pauses == [parser.RETRY_DELAY]          # one pause, between the two attempts
    assert "refused" in parser.last_connect_error

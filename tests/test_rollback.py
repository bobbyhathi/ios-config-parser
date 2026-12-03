"""The VRF rollback script: removes only what nothing else uses, top-down.

Fixtures are synthetic: fictional names and documentation-range addresses.
"""
ROUTER = """
vrf definition RED
 rd 65000:1
 address-family ipv4
 exit-address-family
!
vrf definition BLUE
 rd 65000:2
!
ip sla 100
 icmp-echo 192.0.2.2
ip sla schedule 100 life forever start-time now
track 100 ip sla 100 reachability
!
crypto ipsec transform-set TS-RED esp-aes 256 esp-sha256-hmac
 mode tunnel
!
crypto ipsec transform-set TS-COMMON esp-aes 256 esp-sha256-hmac
 mode tunnel
!
crypto ipsec profile IPSEC-RED
 set transform-set TS-RED
!
crypto ipsec profile IPSEC-COMMON
 set transform-set TS-COMMON
!
interface GigabitEthernet0/2
 encapsulation dot1Q 100
 ip address 203.0.113.9 255.255.255.252
!
interface GigabitEthernet0/3
 vrf forwarding RED
 ip address 192.0.2.1 255.255.255.0
!
interface Tunnel1
 vrf forwarding RED
 tunnel destination 198.51.100.1
 tunnel protection ipsec profile IPSEC-RED
!
interface Tunnel2
 vrf forwarding RED
 tunnel destination 198.51.100.2
 tunnel protection ipsec profile IPSEC-COMMON
!
interface Tunnel9
 description global-table tunnel
 tunnel destination 198.51.100.9
 tunnel protection ipsec profile IPSEC-COMMON
!
router bgp 65000
 address-family ipv4
  neighbor 203.0.113.10 route-map RM-GLOBAL out
 exit-address-family
 !
 address-family ipv4 vrf RED
  neighbor 192.0.2.2 route-map RM-RED in
  neighbor 192.0.2.2 route-map RM-BOTH out
 exit-address-family
 !
 address-family ipv6 vrf RED
  neighbor 2001:db8::2 remote-as 64500
 exit-address-family
 !
 address-family ipv4 vrf BLUE
  neighbor 192.0.2.6 route-map RM-BOTH out
 exit-address-family
!
ip prefix-list PL-RED seq 5 permit 192.0.2.0/24
ip prefix-list PL-ALSO-GLOBAL seq 5 permit 203.0.113.0/24
!
route-map RM-RED permit 10
 match ip address prefix-list PL-RED PL-ALSO-GLOBAL
!
route-map RM-BOTH permit 10
!
route-map RM-GLOBAL permit 10
 match ip address prefix-list PL-ALSO-GLOBAL
!
ip access-list standard ACL-RED-NAT
 10 permit 192.0.2.0 0.0.0.255
!
ip nat pool POOL-RED 198.51.100.20 198.51.100.20 netmask 255.255.255.252
ip nat inside source list ACL-RED-NAT pool POOL-RED vrf RED overload
ip route vrf RED 0.0.0.0 0.0.0.0 192.0.2.2 track 100
"""


def _script(parse, config=ROUTER, vrf="RED"):
    return "\n".join(parse(config).generate_rollback_script(vrf))


def test_removes_what_only_this_vrf_uses(parse):
    text = _script(parse)
    for command in ("no track 100", "no ip sla 100", "no crypto ipsec profile IPSEC-RED",
                    "no crypto ipsec transform-set TS-RED", "no route-map RM-RED",
                    "no ip prefix-list PL-RED", "no ip access-list standard ACL-RED-NAT",
                    "no ip nat pool POOL-RED", "no vrf definition RED"):
        assert f"\n{command}\n" in text


def test_keeps_what_another_vrf_uses(parse):
    text = _script(parse)
    assert "\nno route-map RM-BOTH\n" not in text
    assert "! Kept: Route Map 'RM-BOTH', also used by VRF BLUE" in text


def test_keeps_what_the_global_configuration_uses(parse):
    text = _script(parse)
    # A global route-map matches this prefix-list; a global-table tunnel
    # uses this IPsec profile, and with it the transform-set.
    for kept in ("Prefix List 'PL-ALSO-GLOBAL'", "IPSec Profile 'IPSEC-COMMON'"):
        assert f"! Kept: {kept}, also used in the global configuration" in text
    assert "no ip prefix-list PL-ALSO-GLOBAL" not in text
    assert "no crypto ipsec profile IPSEC-COMMON" not in text
    assert "no crypto ipsec transform-set TS-COMMON" not in text
    assert "! Kept: Transform Set 'TS-COMMON', used by IPSec Profile 'IPSEC-COMMON', which is kept" in text


def test_a_number_elsewhere_does_not_keep_a_track(parse):
    # 'dot1Q 100' on a global interface is not track 100.
    assert "\nno track 100\n" in _script(parse)


def test_removes_every_bgp_family_of_the_vrf_and_nothing_else(parse):
    text = _script(parse)
    assert ("router bgp 65000\n no address-family ipv4 vrf RED\n"
            " no address-family ipv6 vrf RED\n!") in text
    assert "BLUE" not in text.split("! --- Interfaces")[0].split("! --- BGP ---")[1]


def test_interfaces_deleted_or_taken_out_of_the_vrf(parse):
    text = _script(parse)
    assert "\nno interface Tunnel1\n" in text and "\nno interface Tunnel2\n" in text
    assert "no interface GigabitEthernet0/3" not in text
    assert "interface GigabitEthernet0/3\n shutdown\n no vrf forwarding RED" in text
    assert "Tunnel9" not in text


def test_nothing_is_removed_while_something_still_points_at_it(parse):
    text = _script(parse)
    order = ["no address-family ipv4 vrf RED", "no ip route vrf RED",
             "no ip nat inside source list ACL-RED-NAT", "no interface Tunnel1",
             "no track 100", "no ip sla 100", "no crypto ipsec profile IPSEC-RED",
             "no crypto ipsec transform-set TS-RED", "no route-map RM-RED",
             "no ip prefix-list PL-RED", "no ip access-list standard ACL-RED-NAT",
             "no ip nat pool POOL-RED", "no vrf definition RED"]
    positions = [text.index(command) for command in order]
    assert positions == sorted(positions)


def test_shared_ike_policies_are_kept_on_the_sample(parse, sample_config):
    text = _script(parse, sample_config, "PARTNER-VPN-CONTOSO")
    assert "no crypto ikev2 policy" not in text
    assert "! Kept: IKEv2 Policy '10', also used by VRF PARTNER-VPN-FABRIKAM" in text
    assert "\nno crypto ikev2 keyring CONTOSO-KEYRING\n" in text
    assert "FABRIKAM-KEYRING" not in text


def test_unknown_vrf_gives_no_script(parse):
    assert parse(ROUTER).generate_rollback_script("NOPE") is None

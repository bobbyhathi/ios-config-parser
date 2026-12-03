"""
Builds the parser's per-VRF data from iosstd's VRF slices.

iosstd (the ios-config-standardizer package) decides which lines of a router
config belong to each VRF: its definition and interfaces, its BGP
address-families under their real 'router bgp' header, its NAT rules and
static routes, and everything those name, followed outwards: route-maps,
prefix-lists, ACLs, NAT pools, the crypto chain, IKEv2 policies and
proposals, tracks and IP SLAs. It keeps every line exactly as written and
reports objects that more than one VRF uses.

This module sorts each slice's blocks into the dictionary the rest of the
app reads (ConfigParser.vrfs), so the UI, summaries, troubleshooting and
JSON keep working unchanged. The slice text itself is kept as well: it is
the VRF's config as the router has it, ready to write out or show.
"""
import re

from iosstd import slice_by_vrf
from iosstd.blocks import parse_blocks


def config_text(config_lines):
    """Join config lines, with or without their newlines, into one string."""
    return "\n".join(line.rstrip("\r\n") for line in config_lines)


def _name(header, index):
    parts = header.split()
    return parts[index] if len(parts) > index else ""


def _file_block(data, block):
    """Put one top-level block of a VRF's slice where the app expects it."""
    header = block.header
    low = header.lower()
    lines = list(block.lines)

    if low.startswith(("vrf definition ", "ip vrf ")):
        data['definition'] = lines
    elif low.startswith("interface "):
        data['interfaces'].append(lines)
        protection = re.search(r'tunnel protection ipsec profile (\S+)', block.text)
        if low.startswith("interface tunnel") and protection:
            data['tunnel_interfaces'].append({'interface': lines,
                                              'ipsec_profile': protection.group(1)})
    elif low.startswith("ip nat inside source static "):
        data['nat'].extend(lines)
    elif low.startswith("ip nat outside source static "):
        data['nat_outside'].extend(lines)
    elif low.startswith("ip nat inside source route-map "):
        data['nat_inside_dynamic2'].extend(lines)
    elif low.startswith("ip nat inside source list "):
        data['nat_inside_dynamic'].extend(lines)
    elif low.startswith("ip nat pool "):
        data['nat_pool'].extend(lines)
    elif low.startswith("ip access-list standard "):
        data['acls'][_name(header, 3)] = lines
    elif low.startswith("ip access-list extended "):
        data['ext_acls'][_name(header, 3)] = lines
        data['acl_extended'].add(_name(header, 3))
    elif low.startswith("ip sla "):
        data['ip_sla'].append(lines)
    elif low.startswith("track "):
        data['tracking'].append(lines)
    elif low.startswith("ip route vrf "):
        data['static_routes'].extend(lines)
    elif low.startswith("router bgp "):
        data['bgp'].extend(lines)
        data['asn'] = _name(header, 2)
    elif low.startswith("route-map "):
        data['route_maps'].add(_name(header, 1))
    elif low.startswith("ip prefix-list "):
        data['prefix_lists'].add(_name(header, 2))
    elif low.startswith("crypto ikev2 keyring "):
        data['ikev2']['keyring'].append(lines)
    elif low.startswith("crypto ikev2 policy "):
        data['ikev2']['policy'].append(lines)
    elif low.startswith("crypto ikev2 profile "):
        data['ikev2']['profile'].append(lines)
    elif low.startswith("crypto ikev2 proposal "):
        data['ikev2']['proposal'].append(lines)
    elif low.startswith("crypto ipsec profile "):
        data['ipsec']['profile'].append(lines)
    elif low.startswith("crypto ipsec transform-set "):
        data['ipsec']['transform_set'].append(lines)
    else:
        data.setdefault('other', []).append(lines)


def populate(config_parser, config_lines):
    """Fill config_parser.vrfs, .route_maps and .prefix_lists from iosstd.

    Returns ``(slices, shared, global_config)``: the iosstd VrfSlice for each
    VRF, by name, the objects more than one VRF uses, and the configuration
    no VRF claims.
    """
    text = config_text(config_lines)
    slices, shared, global_config = slice_by_vrf(text)

    # Every route-map and prefix-list on the box, by name: the UI and the
    # JSON export look their contents up here.
    for block in parse_blocks(text):
        low = block.header.lower()
        if low.startswith("route-map "):
            config_parser.route_maps[_name(block.header, 1)].extend(block.lines)
        elif low.startswith("ip prefix-list "):
            config_parser.prefix_lists[_name(block.header, 2)].extend(block.lines)

    # The box's AS number, for VRFs with no BGP section of their own.
    box_asn = re.search(r'^router bgp (\S+)', text, re.MULTILINE)

    by_name = {}
    for piece in slices:
        data = config_parser.vrfs[piece.vrf_name]   # a defaultdict: creates the entry
        data['asn'] = box_asn.group(1) if box_asn else None
        for block in parse_blocks(piece.config):
            _file_block(data, block)
        # Route-maps a BGP neighbour names but the config never defines still
        # matter to troubleshooting ('show route-map X' says they are missing).
        data['route_maps'].update(piece.referenced.get("Route Map", set()))
        by_name[piece.vrf_name] = piece

    return by_name, shared, global_config

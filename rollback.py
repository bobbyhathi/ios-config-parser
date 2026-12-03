"""
Builds the script that removes one VRF, and everything only it uses, from a
router.

Ownership comes from iosstd's slice of the VRF: its own lines, and every
object those name. An object is removed only if nothing else on the router
uses it: not another VRF (iosstd's shared objects) and not the global
configuration (the lines no VRF claims, such as the global BGP table, a
global-table tunnel or a vty access-class). What is kept is listed, with why.

Removal runs top-down, so nothing is removed while something still points
at it:

1. BGP: the VRF's address-families, so its peers go down cleanly.
2. Static routes and NAT rules.
3. Interfaces. Tunnels, sub-interfaces and other virtual interfaces are
   deleted. A physical interface cannot be, so it is shut down and taken
   out of the VRF, which also removes its IP addresses.
4. Tracks, then the IP SLA operations behind them.
5. The crypto chain: IPsec profiles, IKEv2 profiles, IKEv2 policies and
   proposals, keyrings, transform-sets. The tunnels are gone by now, so IOS
   no longer reports them in use.
6. Route-maps, then the prefix-lists and ACLs they match, then NAT pools.
7. The VRF definition itself.
"""
import re
from datetime import datetime

from iosstd.blocks import parse_blocks
from iosstd.slicing import DEFINITION_PATTERNS

# Removal order within the object steps (4 to 6).
REMOVE_ORDER = (
    ("Track", "no track {}"),
    ("IP SLA", "no ip sla {}"),
    ("IPSec Profile", "no crypto ipsec profile {}"),
    ("IKEv2 Profile", "no crypto ikev2 profile {}"),
    ("IKEv2 Policy", "no crypto ikev2 policy {}"),
    ("IKEv2 Proposal", "no crypto ikev2 proposal {}"),
    ("IKEv2 Keyring", "no crypto ikev2 keyring {}"),
    ("Transform Set", "no crypto ipsec transform-set {}"),
    ("Route Map", "no route-map {}"),
    ("Prefix List", "no ip prefix-list {}"),
    ("Extended ACL", "no ip access-list extended {}"),
    ("Standard ACL", "no ip access-list standard {}"),
    ("NAT Pool", "no ip nat pool {}"),
)

# Where a numbered object can be named. A bare number would match any
# number in the global config, such as a VLAN or a sequence number.
_NUMBERED_REFERENCE = {
    "Track": r'\btrack\s+{}\b',
    "IP SLA": r'\bip\s+sla\s+(?:schedule\s+)?{}\b',
    "IKEv2 Policy": r'^crypto\s+ikev2\s+policy\s+{}\s*$',
    "IKEv2 Proposal": r'\bproposal\s+(?:\S+\s+)*{}\b',
    "Extended ACL": r'\b(?:list|access-group|access-class|address)\s+{}\b',
    "Standard ACL": r'\b(?:list|access-group|access-class|address)\s+{}\b',
}

# Interfaces IOS can delete outright.
_VIRTUAL = ("tunnel", "loopback", "vlan", "bdi", "virtual-template", "dialer")


def _defined_objects(slice_text):
    """``(kind, name)`` of every object whose definition is in the slice."""
    found = []
    for block in parse_blocks(slice_text):
        for kind, pattern in DEFINITION_PATTERNS.items():
            match = re.match(pattern, block.header, re.IGNORECASE)
            if match and (kind, match.group(1)) not in found:
                found.append((kind, match.group(1)))
    return found


def _used_globally(kind, name, global_text):
    """Whether this text (the global configuration, say) names this object."""
    if name.isdigit() and kind in _NUMBERED_REFERENCE:
        pattern = _NUMBERED_REFERENCE[kind].format(re.escape(name))
    else:
        # A whole name: IOS names may contain hyphens, which \b treats as a
        # word break, so 'RM-A' must not match inside 'RM-A-2'.
        pattern = rf'(?<![\w-]){re.escape(name)}(?![\w-])'
    return re.search(pattern, global_text, re.IGNORECASE | re.MULTILINE) is not None


def _plan_objects(vrf, slice_text, shared_with, global_text):
    """``(removal commands, kept notes)`` for the objects the VRF's slice defines.

    An object is kept if another VRF or the global configuration uses it,
    and so is everything a kept object uses: a transform-set stays with the
    IPsec profile that names it.
    """
    owned = _defined_objects(slice_text)
    definitions = {}
    for block in parse_blocks(slice_text):
        for kind, pattern in DEFINITION_PATTERNS.items():
            match = re.match(pattern, block.header, re.IGNORECASE)
            if match:
                definitions.setdefault((kind, match.group(1)), []).append(block.text)

    reasons = {}
    for key in owned:
        if shared_with.get(key):
            reasons[key] = f"also used by VRF {', '.join(shared_with[key])}"
        elif _used_globally(key[0], key[1], global_text):
            reasons[key] = "also used in the global configuration"

    # Whatever a kept object names stays too, until nothing more is added.
    changed = True
    while changed:
        changed = False
        for holder in [k for k in owned if k in reasons]:
            text = "\n".join(definitions.get(holder, []))
            for key in owned:
                if key not in reasons and key != holder and _used_globally(key[0], key[1], text):
                    reasons[key] = f"used by {holder[0]} '{holder[1]}', which is kept"
                    changed = True

    removals, kept = [], []
    for kind, command in REMOVE_ORDER:
        for key in (k for k in owned if k[0] == kind):
            if key in reasons:
                kept.append(f"! Kept: {kind} '{key[1]}', {reasons[key]}")
            else:
                removals.append(command.format(key[1]))
    return removals, kept


def build_rollback(vrf, vrf_slice, shared, global_text, now=None):
    """Return the rollback script for ``vrf`` as a list of lines.

    ``vrf_slice`` is iosstd's VrfSlice for it, ``shared`` iosstd's shared
    objects, and ``global_text`` the configuration no VRF claims.
    """
    now = now or datetime.now()
    blocks = parse_blocks(vrf_slice.config)
    shared_with = {(s.kind, s.name): [v for v in s.vrfs if v != vrf] for s in shared}

    out = [
        f"! Rollback script for VRF {vrf}",
        f"! Generated at {now.strftime('%Y-%m-%d %H:%M:%S')}",
        "!",
        "! This removes the VRF and everything only it uses. It drops the VRF's",
        "! tunnels, BGP peers and NAT translations: run it in a maintenance window,",
        "! and read it first. Paste it in configuration mode.",
        f"! Clear the VRF's NAT translations first ('clear ip nat translation vrf {vrf} *'):",
        "! with translations active, IOS asks to confirm removing a NAT rule, and a",
        "! pasted script answers with its next line.",
        "!",
    ]

    # 1. BGP address-families, under the process that holds them.
    for block in blocks:
        if block.starts_with("router bgp"):
            families = [line.strip() for line in block.body
                        if re.match(rf'^\s*address-family\s+\S+\s+vrf\s+{re.escape(vrf)}\s*$',
                                    line, re.IGNORECASE)]
            if families:
                out += ["! --- BGP ---", block.header]
                out += [f" no {family}" for family in families]
                out += ["!"]

    # 2. Static routes and NAT rules.
    routes = [b.header for b in blocks if b.starts_with("ip route vrf")]
    nat_rules = [b.header for b in blocks
                 if re.match(r'^ip\s+nat\s+(?:inside|outside)\s+source\b', b.header, re.IGNORECASE)]
    if routes or nat_rules:
        out += ["! --- Static routes and NAT rules ---"]
        out += [f"no {line}" for line in routes + nat_rules]
        out += ["!"]

    # 3. Interfaces.
    interfaces = [b.header.split()[1] for b in blocks if b.starts_with("interface ")]
    if interfaces:
        out += ["! --- Interfaces ---"]
        for name in interfaces:
            if "." in name or name.lower().startswith(_VIRTUAL):
                out.append(f"no interface {name}")
            else:
                out += [f"! {name} is physical and cannot be deleted. Taking it out of the",
                        "! VRF also removes its IP addresses.",
                        f"interface {name}", " shutdown", f" no vrf forwarding {vrf}", "!"]
        out += ["!"]

    # 4 to 6. Objects, each only if nothing else uses it.
    removals, kept = _plan_objects(vrf, vrf_slice.config, shared_with, global_text)
    if removals:
        out += ["! --- Objects only this VRF uses ---"] + removals + ["!"]

    # 7. The VRF itself.
    definition = next((b.header for b in blocks
                       if re.match(r'^(?:vrf\s+definition|ip\s+vrf)\s', b.header, re.IGNORECASE)), None)
    if definition:
        out += ["! --- The VRF ---", f"no {definition}", "!"]

    if kept:
        out += ["! --- Not removed: something else on the router uses these ---"] + kept + ["!"]
    out.append("end")
    return out

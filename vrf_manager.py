"""
Per-VRF analysis on top of the parsed VRF data: site role and summaries.

Which lines belong to each VRF is decided by iosstd; see iosstd_adapter.py.
"""
import re


class VRFManager:
    def __init__(self, config_parser):
        self.parser = config_parser
        
    # A community whose second half is exactly 6300 (Primary) or 6200
    # (Secondary): '65000:6300' but not '65000:63000' or '6300:100'.
    _PRIMARY = re.compile(r'(?<![\w:])\d+:6300(?![\w:])')
    _SECONDARY = re.compile(r'(?<![\w:])\d+:6200(?![\w:])')

    def _identify_vrf_site_role(self):
        """Identifies the primary/secondary site role for each VRF based on BGP communities."""
        for vrf_name, vrf_data in self.parser.vrfs.items():
            vrf_data['site_role'] = 'Unknown' # Default

            # Check BGP config within this VRF for route-maps
            for bgp_line in vrf_data.get('bgp', []):
                rm_matches = re.findall(r'route-map (\S+)', bgp_line)
                for rm_name in rm_matches:
                    if rm_name in self.parser.route_maps:
                        for rm_line in self.parser.route_maps[rm_name]:
                            if 'set community' in rm_line:
                                if self._PRIMARY.search(rm_line):
                                    vrf_data['site_role'] = 'Primary'
                                    break # Found primary, no need to check further for this VRF
                                elif self._SECONDARY.search(rm_line):
                                    vrf_data['site_role'] = 'Secondary'
                                    # Don't break yet, a primary might override secondary
                        if vrf_data['site_role'] == 'Primary':
                            break # Found primary, no need to check further for this VRF
                if vrf_data['site_role'] == 'Primary':
                    break # Found primary, no need to check further for this VRF

    def generate_all_vrf_summaries(self):
        """Generate summaries for all VRFs"""
        summaries = []
        
        for vrf_name, vrf_data in self.parser.vrfs.items():
            summary = {
                'vrf_name': vrf_name,
                'tunnel_interfaces': 0,
                'has_outside_nat': False,
                'has_inside_nat': False,
                'has_dynamic_nat': False,
                'acl_count': 0,
                'site_role': vrf_data.get('site_role', 'Unknown'),
                'interface_count': 0,
                'static_route_count': len(vrf_data.get('static_routes', [])),
                'bgp_configured': len(vrf_data.get('bgp', [])) > 0,
                'ipsec_profiles': len(vrf_data.get('ipsec', {}).get('profile', [])),
                'total_nat_rules': 0
            }
            
            # Count tunnel interfaces and total interfaces
            for interface_block in vrf_data.get('interfaces', []):
                if interface_block:
                    summary['interface_count'] += 1
                    if 'Tunnel' in interface_block[0]:
                        summary['tunnel_interfaces'] += 1
            
            # Check NAT types and count rules
            nat_inside = len(vrf_data.get('nat', []))
            nat_outside = len(vrf_data.get('nat_outside', []))
            nat_dynamic = len(vrf_data.get('nat_inside_dynamic', [])) + len(vrf_data.get('nat_inside_dynamic2', []))
            
            summary['has_inside_nat'] = nat_inside > 0
            summary['has_outside_nat'] = nat_outside > 0
            summary['has_dynamic_nat'] = nat_dynamic > 0
            summary['total_nat_rules'] = nat_inside + nat_outside + nat_dynamic
            
            # Count ACLs
            summary['acl_count'] = len(vrf_data.get('acls', {})) + len(vrf_data.get('ext_acls', {}))
            
            # Add migration complexity score (simple heuristic)
            complexity_score = 0
            if summary['tunnel_interfaces'] > 0:
                complexity_score += 2
            if summary['bgp_configured']:
                complexity_score += 2
            if summary['total_nat_rules'] > 0:
                complexity_score += 1
            if summary['acl_count'] > 0:
                complexity_score += 1
                
            summary['migration_complexity'] = complexity_score
            
            summaries.append(summary)
        
        return sorted(summaries, key=lambda x: x['vrf_name'])

import json
import re
from typing import Dict, List
import numpy as np

from suzieq.poller.worker.services.service import Service
from suzieq.shared.utils import (expand_nxos_ifname,
                                 get_timestamp_from_cisco_time,
                                 get_timestamp_from_junos_time,
                                 parse_relative_timestamp, routeros_int)


class RoutesService(Service):
    """routes service. Different class because vrf default needs to be added"""

    def clean_json_input(self, data):
        """Junos JSON data for some older ver needs some work"""

        devtype = data.get("devtype", None)
        if devtype.startswith('junos'):
            data['data'] = data['data'].replace('}, \n    }\n', '} \n    }\n')
            return data['data']

        return data['data']

    def _fix_ipvers(self, entry):
        '''Fix IP version of entry'''
        if ':' in entry['prefix']:
            entry['ipvers'] = 6
        else:
            entry['ipvers'] = 4

    def _common_data_cleaner(self, processed_data, _):
        for entry in processed_data:
            self._fix_ipvers(entry)

        return processed_data

    def _clean_eos_data(self, processed_data, _):
        '''Massage EVPN routes'''
        for entry in processed_data:
            if entry['nexthopIps']:
                nexthop = entry['nexthopIps'][0]
                if 'vtepAddr' in nexthop:
                    nexthop = entry['nexthopIps'][0]
                    entry['nexthopIps'] = [nexthop['vtepAddr']]
                    entry['oifs'] = ['_nexthopVrf:default']
            elif entry.get('_vtepAddr', []):
                entry['nexthopIps'] = entry['_vtepAddr']
                entry['oifs'] = len(entry['nexthopIps']) * \
                    ['_nexthopVrf:default']
            entry['protocol'] = entry['protocol'].lower()
            if entry['protocol'] == 'connected':
                entry['nexthopIps'] = []
            entry['preference'] = int(entry.get('preference', 0))
            entry['metric'] = int(entry.get('metric', 0))
            self._fix_ipvers(entry)

        return processed_data

    def _clean_linux_data(self, processed_data, _):
        """Clean Linux ip route data"""
        drop_indices: List[int] = []
        id_vrf_match: Dict[str, str] = {}

        for i, entry in enumerate(processed_data):
            if table_id := entry.get('table_id'):
                id_vrf_match[table_id] = entry.get('vrf') or 'default'
                drop_indices.append(i)
                continue
            if vrf_id := entry.get('vrf_id'):
                entry["vrf"] = id_vrf_match.get(vrf_id) or 'default'
            else:
                entry["vrf"] = entry.get("vrf") or "default"
            entry["metric"] = entry["metric"] or 20
            entry['preference'] = entry['metric']
            for ele in ["nexthopIps", "oifs"]:
                entry[ele] = entry[ele] or [""]
            entry['hardwareProgrammed'] = 'unknown'
            entry["weights"] = entry["weights"] or [1]
            if entry['prefix'] == 'default':
                if any(':' in x for x in entry['nexthopIps']):
                    entry['prefix'] = '::0/0'
                else:
                    entry['prefix'] = '0.0.0.0/0'

            self._fix_ipvers(entry)

            if '/' not in entry['prefix']:
                if entry['ipvers'] == 6:
                    entry['prefix'] += '/128'
                else:
                    entry['prefix'] += '/32'
            if not entry["action"]:
                entry["action"] = "forward"
            elif entry["action"] == "blackhole":
                entry["oifs"] = ["blackhole"]

            entry['inHardware'] = True  # Till the offload flag is here

        if drop_indices:
            processed_data = np.delete(
                processed_data, drop_indices).tolist()   # type: ignore

        return processed_data

    def _clean_cumulus_data(self, processed_data, raw_data):
        return self._clean_linux_data(processed_data, raw_data)

    def _clean_sonic_data(self, processed_data, raw_data):
        return self._clean_linux_data(processed_data, raw_data)

    # pylint: disable=too-many-statements
    def _clean_junos_data(self, processed_data, raw_data):
        """Clean VRF name in JUNOS data"""

        drop_entries_idx = []
        prefix_entries = {}

        for i, entry in enumerate(processed_data):

            if '_vtepAddr' in entry:
                # Get the entry from the prefix DB. We have the correct NH
                pentry = prefix_entries.get(entry['prefix'], None)
                if not pentry:
                    drop_entries_idx.append(i)
                    continue
                pentry['nexthopIps'] = [entry['_vtepAddr']]
                pentry['oifs'] = ['_nexthopVrf:default']
                drop_entries_idx.append(i)
                continue

            if entry.get('prefix', None) is None:
                drop_entries_idx.append(i)
                continue

            if entry.get('protocol', '') == 'direct':
                entry['protocol'] = 'connected'
            vrf = entry.pop("vrf")[0]['data']
            vers = 0
            if vrf == "inet.0":
                vrf = "default"
                vers = 4
            elif vrf == "inet6.0":
                vrf = "default"
                vers = 6
            else:
                words = vrf.split('.')
                vrf = words[0]
                family = words[1]
                if family == "inet":
                    vers = 4
                elif family == "inet6":
                    vers = 6
            entry['vrf'] = vrf
            entry['ipvers'] = vers

            if entry['_localif']:
                entry['oifs'] = [entry['_localif']]

            entry['protocol'] = entry['protocol'].lower()
            if entry['_rtlen'] != 0:
                drop_entries_idx.append(i)

            if entry.get('asPathList', []):
                entry['asPathList'] = entry['asPathList'].split()

            prefix_entries[entry['prefix']] = entry

            lastChange = entry.get('statusChangeTimestamp', [''])
            if lastChange:
                entry['statusChangeTimestamp'] = get_timestamp_from_junos_time(
                    lastChange, raw_data[0]['timestamp']/1000)
            else:
                entry['statusChangeTimestamp'] = 0

            entry['active'] = entry['_activeTag'] in ['*', '@', '#']

            entry['preference'] = int(entry.get('preference', 0))
            entry['metric'] = int(entry.get('metric', 0))
            if entry.get('nexthopIps', '') == [None]:
                entry['nexthopIps'] = ['']

            entry['action'] = entry.get('action', '').lower()
            if not entry['action']:
                entry['action'] = 'forward'

            if entry['action'] == "discard":
                entry['action'] = 'drop'
            entry.pop('_localif')
            entry.pop('_activeTag')

        processed_data = np.delete(processed_data,
                                   drop_entries_idx).tolist()

        return processed_data

    def _clean_nxos_data(self, processed_data, raw_data):

        drop_indices = []

        for i, entry in enumerate(processed_data):
            if 'prefix' not in entry or not entry['prefix']:
                drop_indices.append(i)
                continue

            entry['protocol'] = entry.get('protocol', '').split('-')[0]

            entry['metric'] = [int(x) if x is not None else 0
                               for x in entry.get('metric', [])]
            entry['metric'] = entry['metric'][0]
            try:
                entry['preference'] = int(entry.get('preference', [0])[0])
            except ValueError:
                entry['preference'] = 0

            oiflist = []
            for oif in entry['oifs']:
                if oif:
                    oif = expand_nxos_ifname(oif)
                    oiflist.append(oif)
            entry['oifs'] = oiflist

            nhips = []
            nhoifs = []
            for ent in entry['nexthopIps']:
                if '%' in ent:
                    nhip, vrf = ent.split('%')
                    nhips.append(nhip)
                    nhoifs.append(f'_nexthopvrf:{vrf}')

            if nhips:
                entry['nexthopIps'] = nhips
                entry['oifs'] = nhoifs

            if not entry['oifs']:
                oiflist = []
                for nhv in entry.get('_nexthopVrf', []):
                    if nhv:
                        oiflist.append(f'_nexthopVrf:{nhv}')
                entry['oifs'] = oiflist

            if 'discard' in entry.get('_routeAction', []):
                entry['action'] = 'drop'
            else:
                entry['action'] = 'forward'

            # Right now we only store the timestamp of the first NH change
            # The correct thing to do is to take all NH timestamps, and take
            # the latest one: TODO
            lastChange = entry.get('statusChangeTimestamp', [''])
            if isinstance(lastChange, list):
                lastChange = lastChange[0]
            if lastChange:
                entry['statusChangeTimestamp'] = get_timestamp_from_cisco_time(
                    lastChange, raw_data[0]['timestamp']/1000)
            else:
                entry['statusChangeTimestamp'] = 0

            if (protocol := entry.get('protocol', '')) == 'bgp':
                rt_tag = entry.get('routeTag', [])
                if isinstance(rt_tag, str):
                    # This is for older versions of NXOS
                    entry['asPathList'] = re.findall(r'\d+', rt_tag)
                else:
                    entry['asPathList'] = rt_tag or []

            if protocol == 'direct':
                entry['protocol'] = 'connected'

            self._fix_ipvers(entry)

        processed_data = np.delete(processed_data, drop_indices).tolist()
        return processed_data

    def _clean_iosxr_data(self, processed_data, raw_data):

        proto_map = {'C': ['connected', ''], 'S': ['static', ''],
                     'R': ['rip', ''], 'B': ['bgp', ''],
                     'D': ['eigrp', ''], 'EX': ['eigrp', 'external'],
                     'O': ['ospf' ''], 'O IA': ['ospf', 'interarea'],
                     'O N1': ['ospf', 'nssa-ext1'],
                     'O N2': ['ospf', 'nssa-ext2'],
                     'O E1': ['ospf', 'external-1'],
                     'O E2': ['ospf', 'external-2'], 'E': ['igp', ''],
                     'i': ['isis', ''], 'i L1': ['isis', 'level-1'],
                     'i L2': ['isis', 'level-2'],
                     'i ia': ['isis', 'interarea'],
                     'i su': ['isis', 'summary-null'], 'U': ['static', 'user'],
                     'o': ['odr', ''], 'L': ['local', ''], 'G': ['dagr', ''],
                     'l': ['lisp', ''], 'M': ['mobile', ''],
                     'a': ['application', ''], 'r': ['rpl', ''],
                     't': ['te', ''],
                     'A': ['access', ''], '!': ['backup', '']}

        for entry in processed_data:
            entry['protocol'] = proto_map.get(entry.get('protocol', '')[0],
                                              entry.get('protocol', ''))[0]
            if not entry['vrf']:
                entry['vrf'] = 'default'
            if entry.get('nexthopvrf', ''):
                entry['oifs'] = [f'_nexthopVrf:{entry["nexthopvrf"]}']
            if entry.get('metric', '') == '':
                entry['metric'] = 0
            if entry.get('preference', '') == '':
                entry['preference'] = 0
            self._fix_ipvers(entry)
            entry['hardwareProgrammed'] = 'unknown'
            if not entry.get('action', ''):
                entry['action'] = 'forward'
            else:
                entry['action'] = entry.get('action', '').lower()

            if raw_data[0]['devtype'] != 'iosxr':
                # IOS/XE parsing of change timestamp is different
                continue
            lastchange = entry.get('statusChangeTimestamp', '')
            if lastchange:
                if re.match(r'^\d{2}:\d{2}:\d{2}$', lastchange):
                    lastchange = lastchange.split(':')
                    lastchange = (f'{lastchange[0]} hour '
                                  f'{lastchange[1]}:{lastchange[2]} mins ago')
                lastchange = parse_relative_timestamp(
                    lastchange, raw_data[0]['timestamp'], ms=True)
            if lastchange:
                entry['statusChangeTimestamp'] = lastchange.timestamp()*1000
            else:
                entry['statusChangeTimestamp'] = 0

        return processed_data

    def _clean_iosxe_data(self, processed_data, raw_data):
        processed_data = self._clean_iosxr_data(processed_data, raw_data)

        # Some more IOSXE fixes including:
        #  * lowercasing IPv6 addresses
        #  * adding / to host prefixes
        #  * adding IPv4 netmask if not included in the prefix
        #  * Handling status change timestamp
        for entry in processed_data:
            entry['statusChangeTimestamp'] = get_timestamp_from_cisco_time(
                entry['statusChangeTimestamp'], raw_data[0]['timestamp']/1000)
            if ':' in entry['prefix']:
                entry['prefix'] = entry['prefix'].lower()
                if '/' not in entry['prefix']:
                    entry['prefix'] += '/128'
            elif '/' not in entry['prefix']:
                if 'netmask' in entry:
                    entry['prefix'] += '/' + entry['netmask']
                    del entry['netmask']
                else:
                    entry['prefix'] += '/32'
            newnexthops = []
            for ele in entry['nexthopIps']:
                if ':' in ele:
                    newnexthops.append(ele.lower())
                else:
                    newnexthops.append(ele)
            entry['nexthopIps'] = newnexthops

        return processed_data

    def _clean_ios_data(self, processed_data, raw_data):
        return self._clean_iosxe_data(processed_data, raw_data)

    # RouterOS route flag -> SuzieQ protocol, in priority order
    _ROUTEROS_PROTOS = [('_connect', 'connected'), ('_bgp', 'bgp'),
                        ('_ospf', 'ospf'), ('_rip', 'rip'), ('_isis', 'isis'),
                        ('_vpn', 'vpn'), ('_modem', 'modem'),
                        ('_dhcp', 'dhcp'), ('_static', 'static')]

    @staticmethod
    def _routeros_flag(entry, name):
        """RouterOS flags are strings; present-but-empty means set"""
        return str(entry.get(name, 'false')).lower() != 'false'

    @staticmethod
    def _routeros_nexthop(gw: str):
        """Split RouterOS gateway/immediate-gw into (nexthopIp, oif).

        'addr%iface' -> (addr, iface); 'iface' -> ('', iface);
        'addr' -> (addr, ''); 'addr@vrf' -> (addr, '') (vrf suffix dropped).
        """
        gw = gw.split('@', 1)[0]
        if '%' in gw:
            addr, oif = gw.split('%', 1)
            return addr, oif
        if ':' in gw or re.fullmatch(r'\d+\.\d+\.\d+\.\d+', gw):
            return gw, ''
        return '', gw

    @staticmethod
    def _routeros_action_flags(raw_data) -> Dict[tuple, str]:
        """Map (ipvers, .id) -> blackhole/unreachable/prohibit.

        These RouterOS flags are present with an empty string value, which
        the normalizer cannot tell apart from a missing field, so they are
        read from the raw JSON.
        """
        flagmap = {}
        for raw in raw_data or []:
            try:
                rows = json.loads(raw.get('data') or '[]')
            except (TypeError, ValueError):
                continue
            if not isinstance(rows, list):
                continue
            ipvers = 6 if str(raw.get('cmd', '')).startswith('ipv6') else 4
            for row in rows:
                for name in ('blackhole', 'unreachable', 'prohibit'):
                    if name in row and str(row[name]).lower() != 'false':
                        flagmap[(ipvers, row.get('.id'))] = name
                        break
        return flagmap

    def _clean_routeros_data(self, processed_data, raw_data):
        """Clean MikroTik RouterOS ip/route and ipv6/route.

        Only routes that are active (selected into the FIB) are kept, as
        other NOS only report the selected routes. 'main' routing-table is
        the default vrf; other table names are kept as is (internal ids such
        as '*402', which RouterOS reports for unnamed tables, cannot be
        resolved here). Routes with the same vrf/prefix and best distance
        are merged into a single ECMP-style entry, as the key is vrf+prefix
        (this is also how the per-interface fe80::/64 routes get combined).
        """
        groups: Dict[tuple, dict] = {}
        action_flags = self._routeros_action_flags(raw_data)
        for entry in processed_data:
            if (not self._routeros_flag(entry, '_active') or
                    self._routeros_flag(entry, '_inactive') or
                    self._routeros_flag(entry, '_disabled')):
                continue
            # switch ipv6 link-local prefixes look like fe80::%bridge/64
            prefix = re.sub(r'%[^/]*', '', entry['prefix'])
            if '/' not in prefix:
                prefix += '/128' if ':' in prefix else '/32'
            entry['prefix'] = prefix
            self._fix_ipvers(entry)
            if entry.get('vrf', 'main') in ('main', ''):
                entry['vrf'] = 'default'
            entry['preference'] = routeros_int(entry.get('preference'))

            protocol = 'kernel'
            for flag, name in self._ROUTEROS_PROTOS:
                if self._routeros_flag(entry, flag):
                    protocol = name
                    break
            entry['protocol'] = protocol

            action = action_flags.get((entry['ipvers'], entry.get('_id')),
                                      'forward')
            entry['action'] = action

            # RouterOS reports protocol attributes either dotted or dashed
            metric = 0
            for fld in ('_bgpmed', '_bgpmed_dash', '_ospfmetric',
                        '_ospfmetric_dash'):
                metric = routeros_int(entry.get(fld))
                if metric:
                    break
            entry['metric'] = metric
            aspath = entry.get('_aspath') or entry.get('_aspath_dash') or ''
            if aspath:
                entry['asPathList'] = re.findall(r'\d+', aspath)

            if action == 'forward':
                nhip, oif = self._routeros_nexthop(
                    entry.get('_immgw') or entry.get('_gw') or '')
            else:
                nhip, oif = '', action
            entry['nexthopIps'] = [nhip]
            entry['oifs'] = [oif]
            entry['hardwareProgrammed'] = 'unknown'

            for key in [k for k in entry if k.startswith('_')]:
                del entry[key]

            gkey = (entry['vrf'], prefix)
            old = groups.get(gkey)
            if old is None or entry['preference'] < old['preference']:
                groups[gkey] = entry
            elif entry['preference'] == old['preference']:
                for nhip, oif in zip(entry['nexthopIps'], entry['oifs']):
                    if (nhip, oif) not in zip(old['nexthopIps'], old['oifs']):
                        old['nexthopIps'].append(nhip)
                        old['oifs'].append(oif)

        for entry in groups.values():
            entry['weights'] = [1] * len(entry['oifs'])
        return list(groups.values())

    def _clean_panos_data(self, processed_data, raw_data):
        drop_indices = []

        prefix_dict = {}

        for i, entry in enumerate(processed_data):
            entry["nexthopIps"] = [entry["nexthopIps"]]
            entry["oifs"] = [entry["oifs"]] if entry["oifs"] else []

            # process flags
            flags = entry.get("_flags", [])
            # status
            if "A" in flags:
                entry["action"] = "forward"
            else:
                drop_indices.append(i)
                continue

            # protocols
            if "R" in flags:
                entry["protocol"] = "rip"
            if "B" in flags:
                entry["protocol"] = "bgp"
            if "O" in flags:
                entry["protocol"] = "ospf"
            if "H" in flags:
                entry["protocol"] = "local"
                # clear misleading entry for nexthop, panos puts 0.0.0.0
                entry["nexthopIps"] = []
            if 'C' in flags:
                entry['protocol'] = 'connected'

            self._fix_ipvers(entry)

            if entry.get('_age', 0):
                entry['statusChangeTimestamp'] = \
                    (raw_data[0]['timestamp']/1000) - int(entry['_age'])
            if 'E' in flags:
                # ECMP, so attempt to merge with previous entries
                old_entry = prefix_dict.get(entry['prefix'], None)
                if old_entry is None:
                    prefix_dict[entry['prefix']] = entry
                else:
                    old_entry['nexthopIps'] += entry['nexthopIps']
                    old_entry['oifs'] += entry['oifs']
                    drop_indices.append(i)

        processed_data = np.delete(processed_data, drop_indices).tolist()

        return processed_data

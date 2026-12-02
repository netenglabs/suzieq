import re
import numpy as np

from suzieq.poller.worker.services.service import Service
from suzieq.shared.utils import (convert_rangestring_to_list,
                                 convert_macaddr_format_to_colon,
                                 routeros_bool, routeros_int)


class EvpnVniService(Service):
    """evpnVni service. Different class because output needs to be munged"""

    def clean_json_input(self, data):
        """evpnVni JSON output is busted across many NOS. Fix it"""

        devtype = data.get("devtype", None)
        if any(x == devtype for x in ["cumulus", "sonic", "linux"]):
            data['data'] = '[' + re.sub(r'}\n\n{\n', r'},\n\n{\n',
                                        data['data']) + ']'
            return data['data']
        elif devtype.startswith('junos'):
            data['data'] = data['data'].replace('}, \n    }\n', '} \n    }\n')
            return data['data']
        elif devtype == "eos":
            if data.get('cmd', '').startswith('show interfaces Vxlan $'):
                if data['data'].startswith('%'):
                    data['data'] = '{}'
                    return data['data']
        return data['data']

    def _clean_eos_data(self, processed_data, _):
        new_entries = []

        if not processed_data:
            return processed_data

        for entry in processed_data:
            vni2vrfmap = {}
            for vrf in entry['_vrf2VniMap']:
                vni2vrfmap[entry['_vrf2VniMap'][vrf]] = vrf

            vtepMap = entry.get('_vlan2VtepMap', {})
            replType = entry.get('replicationType')
            mcastGroup = entry.get('mcastGroup', '')
            if replType == 'headendVcs':
                replType = 'ingressBGP'
                entry['mcastGroup'] = '0.0.0.0'
            elif mcastGroup and mcastGroup != "0.0.0.0":
                replType = "multicast"
            else:
                replType = ''
                entry['mcastGroup'] = '0.0.0.0'

            for vlan in entry['_vlan2VniMap']:
                new_entry = {}
                vni = entry['_vlan2VniMap'][vlan].get('vni', 0)
                new_entry['vni'] = vni
                new_entry['vrf'] = vni2vrfmap.get(vni, '')
                new_entry['state'] = entry['state']
                new_entry['ifname'] = entry['ifname']
                new_entry['vlan'] = vlan
                new_entry['priVtepIp'] = entry['priVtepIp']
                vteplist = vtepMap.get(vlan, {})
                vteplist = (vteplist.get('remoteVtepAddr', []) +
                            vteplist.get('remoteVtepAddr6', []))
                new_entry['remoteVtepList'] = vteplist
                new_entry['replicationType'] = replType
                new_entry['mcastGroup'] = entry['mcastGroup']
                if new_entry['vrf']:
                    new_entry['type'] = 'L3'
                else:
                    new_entry['type'] = 'L2'
                new_entry['ifname'] = entry.get('ifname', '')

                new_entries.append(new_entry)

        processed_data = new_entries
        return processed_data

    def _clean_cumulus_data(self, processed_data, _):
        """Clean out null entries among other cleanup"""

        del_indices = []
        for i, entry in enumerate(processed_data):
            if entry['vni'] is None:
                del_indices.append(i)
            if entry['mcastGroup'] and entry['mcastGroup'] != "0.0.0.0":
                entry['replicationType'] = 'multicast'
            elif entry['type'] != 'L3':
                entry['replicationType'] = 'ingressBGP'
                entry['mcastGroup'] = "0.0.0.0"
            else:
                entry['replicationType'] = ''
                entry['mcastGroup'] = "0.0.0.0"
                entry['remoteVtepList'] = None

            entry['state'] = entry.get('state', 'up').lower()
            entry['l2VniList'] = set(entry['l2VniList'])
        processed_data = np.delete(processed_data, del_indices).tolist()

        return processed_data

    def _clean_nxos_data(self, processed_data, _):
        """Merge peer records with VNI records to yield VNI-based records"""

        vni_dict = {}
        drop_indices = []

        for i, entry in enumerate(processed_data):
            if not entry['vni']:
                drop_indices.append(i)
                continue

            if entry['_entryType'] == 'VNI':
                etype, vrf = entry['type'].split()
                if etype == 'L3':
                    entry['vrf'] = vrf[1:-1]  # strip off '[' and ']'
                entry['type'] = etype
                if 'sviState' in entry:
                    entry['state'] = entry['sviState'].split()[0].lower()
                if re.search(r'[0-9.]+', entry.get('replicationType', '')):
                    entry['mcastGroup'] = entry['replicationType']
                    entry['replicationType'] = 'multicast'
                elif entry['type'] != 'L3':
                    entry['replicationType'] = 'ingressBGP'
                    entry['mcastGroup'] = "0.0.0.0"
                else:
                    entry['replicationType'] = ''
                    entry['mcastGroup'] = "0.0.0.0"

                # we'll fill this with the peers entries
                entry['remoteVtepList'] = []
                entry['state'] = entry['state'].lower()
                entry['vlan'] = int(entry['vlan'])
                vni_dict[entry['vni']] = entry

            elif entry['_entryType'] == 'peers':
                vni_list = convert_rangestring_to_list(
                    entry.get('_vniList', ''))
                for vni in vni_list:
                    vni_entry = vni_dict.get(vni, None)
                    if vni_entry:
                        vni_entry['remoteVtepList'].append(entry['vni'])
                drop_indices.append(i)

            elif entry['_entryType'] == 'iface':
                if entry.get('encapType', '') != "VXLAN":
                    continue

                for vni, val in vni_dict.items():
                    if val['ifname'] != entry['ifname']:
                        continue
                    val['priVtepIp'] = entry.get('priVtepIp', '')
                    secIP = entry.get('secVtepIp', '')
                    if secIP == '0.0.0.0':
                        secIP = ''
                    val['secVtepIp'] = secIP
                    val['routerMac'] = \
                        convert_macaddr_format_to_colon(
                        entry.get('routerMac', '00:00:00:00:00:00'))

                drop_indices.append(i)

        processed_data = np.delete(processed_data, drop_indices).tolist()

        return processed_data

    def _clean_junos_data(self, processed_data, _):

        newntries = {}

        for entry in processed_data:
            if entry['_entryType'] == 'instance':
                if entry['_vniList'] is None:
                    continue
                for i, vni in enumerate(entry['_vniList']):
                    irb_iflist = entry.get('_irbIfList', [])
                    vrflist = entry.get('_vrfList', [])
                    vlan = entry['_vlanList'][i]
                    irbif = f'irb.{vlan}'
                    try:
                        index = irb_iflist.index(irbif)
                        vrf = vrflist[index]
                    except ValueError:
                        vrf = ''
                    except IndexError:
                        vrf = ''

                    if vni not in newntries:
                        vni_entry = {
                            'vni': int(vni),
                            'remoteVtepList': [],
                            'type': 'L2',
                            'state': 'up',
                            'vlan': int(vlan),
                            'numRemoteVteps': 0,
                            'numMacs': 0,
                            'numArpNd': 0,
                            'vrf': vrf,
                            'os': 'junos'
                        }
                        newntries[vni] = vni_entry
                    continue
            elif entry['_entryType'] == 'l3':
                vni = int(entry.get('vni', '0'))
                priVtepIp = entry.get('priVtepIp', '')

                if not priVtepIp and not vni:
                    continue

                vni_entry = {
                    'vni': vni,
                    'remoteVtepList': [],
                    'priVtepIp': priVtepIp,
                    'type': 'L3',
                    'state': 'up',
                    'numRemoteVteps': 0,
                    'routerMac': entry['routerMac'],
                    'numMacs': 0,
                    'numArpNd': 0,
                    'mcastGroup': '0.0.0.0',
                    'vrf': entry['vrf'],
                    'os': 'junos'
                }
                # Add the primary VTEP IP into the L2 entries as well
                for _, val in newntries.items():
                    val['priVtepIp'] = priVtepIp

                newntries[vni] = vni_entry
                continue
            elif entry['_entryType'] == 'remote':
                priVtepIp = entry.get('priVtepIp', '[{"data": ""}]')[0]['data']
                for i, vni in enumerate(entry.get('_vniList', [])):
                    vni_entry = newntries.get(vni, {})
                    if not vni_entry:
                        vni_entry = {
                            'vni': int(vni),
                            'remoteVtepList': [],
                            'priVtepIp': priVtepIp,
                            'type': 'L2',
                            'state': 'up',
                            'numRemoteVteps': len(entry['_floodVtepList']),
                            'numMacs': 0,
                            'numArpNd': 0,
                            'os': 'junos'
                        }
                        newntries[vni] = vni_entry

                    vni_entry['priVtepIp'] = priVtepIp
                    if entry['replicationType'][i] == '0.0.0.0':
                        vni_entry['replicationType'] = 'ingressBGP'
                        vni_entry['mcastGroup'] = "0.0.0.0"
                    else:
                        vni_entry['replicationType'] = 'multicast'
                        vni_entry['mcastGroup'] = entry['replicationType'][i]

                    vni_entry['remoteVtepList'].append(
                        entry.get('_floodVtepList', ''))

        processed_data = list(newntries.values())
        return processed_data

    def _clean_sonic_data(self, processed_data, raw_data):
        return self._clean_cumulus_data(processed_data, raw_data)

    def _clean_linux_data(self, processed_data, raw_data):
        return self._clean_cumulus_data(processed_data, raw_data)

    @staticmethod
    def _routeros_ports(spec) -> list:
        """Split a comma list of interfaces"""
        return [x.strip() for x in str(spec or '').split(',') if x.strip()]

    def _routeros_vlan_of(self, vxlan: dict, bvlans: list) -> int:
        """VLAN carried by a VXLAN interface: the untagged mapping
        (bridge-pvid) wins, else the lowest VLAN of bridge/vlan entries that
        list the interface as a (current) member"""
        if vxlan.get('_vxBridge') and routeros_int(vxlan.get('_vxPvid')):
            return routeros_int(vxlan['_vxPvid'])
        vids = []
        for ent in bvlans:
            if routeros_bool(ent.get('_bvDisabled')):
                continue
            members = (self._routeros_ports(ent.get('_bvCurTagged')) +
                       self._routeros_ports(ent.get('_bvCurUntagged')) +
                       self._routeros_ports(ent.get('_bvTagged')) +
                       self._routeros_ports(ent.get('_bvUntagged')))
            if vxlan['_vxName'] in members:
                vids.extend(convert_rangestring_to_list(ent['_bvIds']))
        return min(vids) if vids else 0

    def _clean_routeros_data(self, processed_data, _):
        """Build one L2 VNI record per local VXLAN interface whose VNI is
        covered by an enabled routing/bgp/evpn entry.

        Records are told apart by _entryType (vxlan, vtep, fdb, evpn, bvlan).
        remoteVtepList joins the static VTEPs and the remote VTEPs seen in
        the VXLAN FDB (where EVPN-learned VTEPs show up). A group address
        means multicast replication, otherwise EVPN uses ingress replication
        (ingressBGP). The VLAN comes from bridge-pvid or bridge/vlan
        membership, 0 when unmapped. The VRF is left empty for the engine to
        derive from the SVI, unless the EVPN entry names a non-main VRF.
        RouterOS has no L3 VNI (symmetric IRB) yet, so type is always L2.
        """
        by_type = {}
        for ent in processed_data:
            by_type.setdefault(ent.get('_entryType'), []).append(ent)

        evpn = {}
        for ent in by_type.get('evpn', []):
            if routeros_bool(ent.get('_evDisabled')):
                continue
            vrf = ent.get('_evVrf') or ''
            for vni in convert_rangestring_to_list(ent.get('_evVni')):
                evpn[vni] = '' if vrf in ('', 'main') else vrf

        records = []
        for vx in by_type.get('vxlan', []):
            vni = routeros_int(vx['_vxVni'])
            if vni not in evpn:
                continue
            vteps = []
            for ent in by_type.get('vtep', []):
                if ent['_vtIf'] == vx['_vxName']:
                    vteps.append(ent.get('_vtRemote'))
            for ent in by_type.get('fdb', []):
                if ent.get('_fdbIf') == vx['_vxName']:
                    vteps.append(ent.get('_fdbRemote'))
            vteps = list(dict.fromkeys(x for x in vteps if x))
            local = vx.get('_vxLocal') or ''
            group = vx.get('_vxGroup') or ''
            multicast = bool(group) and group != '0.0.0.0'
            up = (routeros_bool(vx.get('_vxRunning')) and
                  not routeros_bool(vx.get('_vxDisabled')))
            records.append({
                'vni': vni,
                'type': 'L2',
                'ifname': vx['_vxName'],
                'state': 'up' if up else 'down',
                'vlan': self._routeros_vlan_of(vx, by_type.get('bvlan', [])),
                'vrf': evpn[vni],
                'priVtepIp': '' if local == '0.0.0.0' else local,
                'remoteVtepList': vteps,
                'replicationType': 'multicast' if multicast else 'ingressBGP',
                'mcastGroup': group if multicast else '0.0.0.0',
            })
        return records

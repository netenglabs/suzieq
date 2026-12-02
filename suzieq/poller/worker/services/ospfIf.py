from ipaddress import ip_address, IPv4Interface

import numpy as np

from suzieq.poller.worker.services.service import Service
from suzieq.shared.utils import parse_routeros_duration


class OspfIfService(Service):
    """OSPF Interface service. Output needs to be munged"""

    def _clean_linux_data(self, processed_data, _):
        vrf_loip = {}

        for entry in processed_data:
            if entry.get('vrf', '') == '':
                entry['vrf'] = 'default'
            if entry['ifname'] == "lo":
                vrf_loip[entry['vrf']] = entry.get('ipAddress')
            entry["networkType"] = entry["networkType"].lower()
            if entry['networkType'] == 'pointopoint':
                entry['networkType'] = 'p2p'
            entry["passive"] = entry["passive"] == "Passive"
            unnumbered = entry["isUnnumbered"] == "UNNUMBERED"
            if unnumbered:
                entry["isUnnumbered"] = True
                entry['ipAddress'] = vrf_loip.get(entry['vrf'], '')

        return processed_data

    def _clean_cumulus_data(self, processed_data, raw_data):
        return self._clean_linux_data(processed_data, raw_data)

    def _clean_sonic_data(self, processed_data, raw_data):
        return self._clean_linux_data(processed_data, raw_data)

    def _clean_eos_data(self, processed_data, _):

        vrf_loip = {}
        vrf_rtrid = {}
        drop_indices = []
        for i, entry in enumerate(processed_data):

            if '_entryType' in entry:
                # Retrieve the VRF and routerID
                vrf_rtrid[entry.get('vrf', 'default')] = \
                    entry.get('routerId', '')
                drop_indices.append(i)
                continue

            if not entry.get('ifname', ''):
                drop_indices.append(i)
                continue

            vrf = entry.get('vrf', '')
            ip_addr = entry.get('ipAddress', '') + '/' + \
                str(entry.get('maskLen', ''))
            entry['ipAddress'] = ip_addr
            if entry['ifname'].startswith("Loopback"):
                if vrf not in vrf_loip or not vrf_loip[vrf]:
                    vrf_loip[vrf] = ip_addr
            if entry.get('passive', False):
                entry['bfdStatus'] = "invalid"
            entry["networkType"] = entry["networkType"].lower()
            entry["isUnnumbered"] = False
            if entry.get('state', '') in ['dr', 'p2p', 'backupDr']:
                entry['state'] = 'up'

        for i, entry in enumerate(processed_data):
            if entry.get('ipAddress', '') == vrf_loip.get(
                    entry.get('vrf', ''), ''):
                if not entry.get('type', '') == "loopback":
                    entry['isUnnumbered'] = True
            if entry['vrf'] in vrf_rtrid:
                entry['routerId'] = vrf_rtrid[entry['vrf']]

        processed_data = np.delete(processed_data, drop_indices).tolist()
        return processed_data

    def _clean_junos_data(self, processed_data, _):

        drop_indices = []
        routerId = ''

        for i, entry in enumerate(processed_data):
            if entry['_entryType'] == 'overview':
                routerId = entry['routerId']
                continue

            if not entry.get('ifname', ''):
                drop_indices.append(i)
                continue

            entry['routerId'] = routerId
            # Is this right? Don't have a down interface example
            entry['state'] = 'up'
            entry['passive'] = entry['passive'] == "Passive"
            if entry['networkType'] == "LAN":
                entry['networkType'] = "broadcast"
            entry['stub'] = not entry['stub'] == 'Not Stub'
            entry['ipAddress'] = IPv4Interface(
                f'{entry["ipAddress"]}/{entry["maskLen"]}').with_prefixlen
            entry['maskLen'] = int(entry['ipAddress'].split('/')[1])
            entry['vrf'] = 'default'  # Juniper doesn't provide this info
            entry['authType'] = entry['authType'].lower()
            entry['networkType'] = entry['networkType'].lower()

        # Skip the original record as we don't need the overview record
        processed_data = np.delete(processed_data, drop_indices).tolist()
        return processed_data[1:]

    def _clean_nxos_data(self, processed_data, _):
        areas = {}              # Need to come back to fixup entries
        drop_indices = []

        for i, entry in enumerate(processed_data):
            if not entry.get('ifname', ''):
                drop_indices.append(i)
                continue

            if entry['_entryType'] == 'interfaces':
                entry["networkType"] = entry["networkType"].lower()
                if entry['ifname'].startswith('loopback'):
                    entry['passive'] = True
                entry['ipAddress'] = \
                    f"{entry['ipAddress']}/{entry['maskLen']}"
                if entry['area'] not in areas:
                    areas[entry['area']] = []

                if entry.get('_adminState', '') == "down":
                    entry['state'] = "adminDown"

                areas[entry['area']].append(entry)
            else:
                # ifname is really the area name
                if not entry.get('ifname', []):
                    drop_indices.append(i)
                    continue

                for j, area in enumerate(entry['ifname']):
                    # NXOS doesn't provide the three pieces of data below
                    # in the same command, and so we have to stitch it
                    # together via two diff command outputs. The area and
                    # vrf are the keys we use to tie the records together.
                    for ifentry in areas.get(area, []):
                        if ifentry['vrf'] != entry['vrf']:
                            continue
                        ifentry['routerId'] = entry['routerId']
                        ifentry['authType'] = entry['authType'][j]
                        ifentry['isBackbone'] = area == "0.0.0.0"
                drop_indices.append(i)

        processed_data = np.delete(processed_data, drop_indices).tolist()
        return processed_data

    def _clean_ios_data(self, processed_data, _):

        drop_indices = []
        proc_vrf_map = {}

        for i, entry in enumerate(processed_data):
            if entry.get('_entryType', ''):
                proc_vrf_map[entry.get('_processId', '')] = entry['vrf']
                drop_indices.append(i)
                continue

            if not entry.get('ifname', ''):
                drop_indices.append(i)
                continue

            area = entry.get('area', '')
            if area and area.isdecimal():
                entry['area'] = str(ip_address(int(area)))
            entry["networkType"] = entry["networkType"].lower()
            entry['networkType'] = entry['networkType'] \
                .replace('point_to_point', 'p2p')
            entry["passive"] = entry["passive"] == "stub"
            entry["isUnnumbered"] = entry["isUnnumbered"] == "yes"
            entry['areaStub'] = entry['areaStub'] == "yes"
            entry['helloTime'] = int(
                entry['helloTime']) if entry['helloTime'] else 10  # def value
            entry['deadTime'] = int(
                entry['deadTime']) if entry['deadTime'] else 40  # def value
            entry['retxTime'] = int(
                entry['retxTime']) if entry['retxTime'] else 5  # def value
            proc_id = entry.get('_processId', '')
            if proc_id:
                entry['vrf'] = proc_vrf_map.get(proc_id, 'default')
            if not entry.get('vrf', ''):
                entry['vrf'] = 'default'

            entry['authType'] = entry.get('authType', '').lower()
            entry['nbrCount'] = int(
                entry['nbrCount']) if entry['nbrCount'] else 0
            entry['noSummary'] = entry.get('noSummary', False)
            if entry['state'] == "administratively down":
                entry['state'] = "adminDown"
            else:
                entry['state'] = entry['state'].lower()

        processed_data = np.delete(processed_data, drop_indices).tolist()
        return processed_data

    def _clean_iosxe_data(self, processed_data, raw_data):
        return self._clean_ios_data(processed_data, raw_data)

    @staticmethod
    def _routeros_ospf_split(processed_data):
        """Split merged RouterOS records by origin command using the
        scratch fields only that endpoint provides.
        Returns (interfaces, instances, areas, neighbors)."""
        ifs, insts, areas, nbrs = [], [], [], []
        for ent in processed_data:
            if ent.get('_areaId'):
                areas.append(ent)
            elif ent.get('_iver'):
                insts.append(ent)
            elif ent.get('_ntype') or ent.get('_addr'):
                ifs.append(ent)
            else:
                nbrs.append(ent)
        return ifs, insts, areas, nbrs

    @staticmethod
    def _routeros_ospf_lookup(insts, areas):
        """Return (inst_info, area_id) resolvers.

        inst_info(name) -> (vrf, routerId); with a single instance the
        name need not match (live interface records have no instance
        field). area_id(name, inst) -> dotted area id.
        """
        def inst_info(name):
            cand = [i for i in insts if i.get('_iname') == name]
            if not cand and len(insts) == 1:
                cand = insts
            if not cand:
                return 'default', ''
            vrf = cand[0].get('_ivrf') or 'main'
            return ('default' if vrf == 'main' else vrf,
                    cand[0].get('routerId', ''))

        def area_id(name, inst=''):
            for ar in areas:
                if ar.get('_aname') == name and (
                        not inst or not ar.get('_ainst') or
                        ar.get('_ainst') == inst):
                    return ar['_areaId']
            return '0.0.0.0' if name in ('backbone', '') else name
        return inst_info, area_id

    def _clean_routeros_data(self, processed_data, raw_data):
        """Validated on real data: passive interface + instance + area.
        Untested hypothesis: non-passive states, neighbor counting."""
        ifs, insts, areas, nbrs = self._routeros_ospf_split(processed_data)
        inst_info, area_id = self._routeros_ospf_lookup(insts, areas)
        nbr_cnt = {}
        for nbr in nbrs:
            nbr_cnt[nbr.get('_nifname', '')] = \
                nbr_cnt.get(nbr.get('_nifname', ''), 0) + 1
        out = []
        for ent in ifs:
            addr, _, ifname = ent['_addr'].partition('%')
            vrf, rid = inst_info(ent.get('_inst', ''))
            state = ent.get('_state', '')
            ntype = {'ptp': 'p2p', 'ptmp': 'p2mp', 'nbma': 'nbma',
                     'ptp-unnumbered': 'p2p'}.get(
                         ent.get('_ntype', ''), ent.get('_ntype', ''))
            aid = area_id(ent.get('_area', ''), ent.get('_inst', ''))

            def dur(key):
                try:
                    return int(parse_routeros_duration(ent.get(key, '')))
                except ValueError:
                    return 0
            ent.update({
                'ifname': ifname or addr, 'ipAddress': addr, 'vrf': vrf,
                'routerId': rid, 'area': aid, 'isBackbone': aid == '0.0.0.0',
                'passive': state == 'passive',
                'state': 'down' if state == 'down' else 'up',
                'networkType': ntype, 'helloTime': dur('_hello'),
                'deadTime': dur('_dead'), 'retxTime': dur('_retx'),
                'nbrCount': nbr_cnt.get(ifname, 0),
                'isUnnumbered': ent.get('_ntype') == 'ptp-unnumbered',
                'authType': '', 'areaStub': False, 'noSummary': False,
                'stubType': 'none', 'maskLen': 0,
            })
            ent['instance'] = ent.pop('_inst', '')
            for key in [k for k in ent if k.startswith('_')]:
                del ent[key]
            out.append(ent)
        return out

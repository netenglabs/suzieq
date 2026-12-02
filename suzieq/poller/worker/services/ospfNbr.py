from ipaddress import ip_address

import numpy as np

from suzieq.poller.worker.services.service import Service
from suzieq.shared.utils import (get_timestamp_from_cisco_time,
                                 get_timestamp_from_iosxe_time,
                                 get_timestamp_from_junos_time,
                                 parse_routeros_duration)


class OspfNbrService(Service):
    """OSPF Neighbor service. Output needs to be munged"""

    def frr_convert_reltime_to_epoch(self, reltime, timestamp):
        """Convert string of type 1d12h3m23s into absolute epoch"""
        secs = 0
        s = reltime
        if not reltime:
            return 0

        for t, mul in {
            "w": 3600 * 24 * 7,
            "d": 3600 * 24,
            "h": 3600,
            "m": 60,
            "s": 1,
        }.items():
            v = s.split(t)
            if len(v) == 2:
                secs += int(v[0]) * mul
            s = v[-1]

        return int((timestamp/1000) - secs) * 1000

    def _clean_linux_data(self, processed_data, raw_data):

        if not raw_data:
            return processed_data

        if isinstance(raw_data, list):
            read_from = raw_data[0]
        else:
            read_from = raw_data
        timestamp = read_from["timestamp"]

        for entry in processed_data:
            entry["vrf"] = "default"
            entry["state"] = entry["state"].lower()
            entry["lastUpTime"] = self.frr_convert_reltime_to_epoch(
                entry["lastUpTime"], timestamp
            )
            entry["lastDownTime"] = self.frr_convert_reltime_to_epoch(
                entry["lastDownTime"], timestamp
            )
            if entry["lastUpTime"] > entry["lastDownTime"]:
                entry["lastChangeTime"] = entry["lastUpTime"]
            else:
                entry["lastChangeTime"] = entry["lastDownTime"]
            entry["areaStub"] = entry["areaStub"] == "[Stub]"
            if not entry["bfdStatus"]:
                entry["bfdStatus"] = "disabled"
            else:
                entry["bfdStatus"] = entry['bfdStatus'].lower()

        return processed_data

    def _clean_cumulus_data(self, processed_data, raw_data):
        return self._clean_linux_data(processed_data, raw_data)

    def _clean_sonic_data(self, processed_data, raw_data):
        return self._clean_linux_data(processed_data, raw_data)

    def _clean_eos_data(self, processed_data, _):
        for entry in processed_data:
            entry["state"] = entry["state"].lower()
            entry["lastChangeTime"] = int(entry["lastChangeTime"] * 1000)
            # What is provided is the opposite of stub and so we not it
            entry["areaStub"] = not entry["areaStub"]

            bfd_status = entry.get("bfdStatus", '')
            if not bfd_status or (bfd_status == 'adminDown'):
                entry["bfdStatus"] = "disabled"
            else:
                entry["bfdStatus"] = bfd_status.lower()

        return processed_data

    def _clean_junos_data(self, processed_data, raw_data):

        ifentries = {}
        drop_indices = []

        for i, entry in enumerate(processed_data):
            if entry.get('_entryType', '') == '_bfdType':
                ifname = entry.get('ifname', '')
                if not isinstance(ifname, str):
                    # Not a session associated with OSPF
                    drop_indices.append(i)
                    continue
                if ifentries.get(ifname, {}):
                    if any('OSPF' in x for x in entry['_client']):
                        ifentry = ifentries[ifname]
                        ifentry['bfdStatus'] = entry['bfdStatus'].lower()
                drop_indices.append(i)
                continue

            vrf = entry['vrf'][0]['data']
            if vrf == "master":
                entry['vrf'] = "default"
            else:
                entry['vrf'] = vrf

            entry['lastChangeTime'] = get_timestamp_from_junos_time(
                entry['lastChangeTime'], raw_data[0]['timestamp']/1000)
            entry['state'] = entry['state'].lower()
            entry['bfdStatus'] = 'disabled'
            ifentries[entry['ifname']] = entry

        processed_data = np.delete(processed_data, drop_indices).tolist()
        return processed_data

    def _clean_nxos_data(self, processed_data, raw_data):
        for entry in processed_data:
            entry['state'] = entry['state'].lower()
            if entry['numChanges'] == '':
                entry['numChanges'] = 0
            else:
                entry['numChanges'] = int(entry['numChanges'])
            # Cisco's format examples are PT7H28M21S, P1DT4H9M46S
            entry['lastChangeTime'] = get_timestamp_from_cisco_time(
                entry['lastChangeTime'], raw_data[0]['timestamp']/1000)

            if not entry.get("bfdStatus", ''):
                entry["bfdStatus"] = "disabled"
            else:
                entry["bfdStatus"] = entry['bfdStatus'].lower()
        return processed_data

    def _clean_ios_data(self, processed_data, raw_data):
        rel_timestamp = raw_data[0]['cmd_timestamp']/1000
        for entry in processed_data:
            # make area the dotted model
            area = entry.get('area', '')
            if area.isdecimal():
                entry['area'] = str(ip_address(int(area)))
            entry['state'] = entry['state'].lower()
            up_ts: int = get_timestamp_from_iosxe_time(entry['lastUpTime'],
                                                       rel_timestamp)
            entry['lastChangeTime'] = up_ts*1000
            entry['lastDownTime'] = 0
            entry['lsaRtxCnt'] = int(entry['lsaRetxCnt'])
            entry['areaStub'] = entry['areaStub'] == 'Stub'
            entry['vrf'] = "default"
            entry['nbrPrio'] = int(entry['nbrPrio']) if entry['nbrPrio'] else 0
            if not entry.get("bfdStatus", ''):
                entry["bfdStatus"] = "unknown"
            else:
                entry["bfdStatus"] = entry['bfdStatus'].lower()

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
        """Untested hypothesis: built from MikroTik v7 docs; the lab has no
        OSPF neighbors."""
        _, insts, areas, nbrs = self._routeros_ospf_split(processed_data)
        inst_info, area_id = self._routeros_ospf_lookup(insts, areas)
        ts_ms = raw_data[0]['timestamp']
        for ent in nbrs:
            vrf, _ = inst_info(ent.get('_inst', ''))
            ent['vrf'] = vrf
            ent['area'] = area_id(ent.get('_area', ''), ent.get('_inst', ''))
            ent['state'] = ent.get('state', '').lower()
            ent['bfdStatus'] = 'disabled'
            ent['lastUpTime'] = 0
            if ent['state'] == 'full' and ent.get('_adjacency'):
                try:
                    ent['lastUpTime'] = int(
                        ts_ms - parse_routeros_duration(ent['_adjacency'])
                        * 1000)
                except ValueError:
                    pass
            ent['instance'] = ent.get('_inst', '')
            for key in [k for k in ent if k.startswith('_')]:
                del ent[key]
        return nbrs

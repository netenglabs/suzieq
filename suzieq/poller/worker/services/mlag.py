from suzieq.poller.worker.services.service import Service
from suzieq.shared.utils import expand_nxos_ifname, routeros_bool


class MlagService(Service):
    """MLAG service. Different class because output needs to be munged"""

    def clean_json_input(self, data):
        """NXOS JSON data needs some work"""

        devtype = data.get("devtype", None)
        if devtype in ["nxos"]:
            if data['data'].startswith('Note: \n'):
                lines = data['data'].splitlines()
                if len(lines) > 3:
                    data['data'] = '\n'.join(lines[2:])
                else:
                    data['data'] = ('{\n"TABLE_orphan_ports": \n{\n'
                                    '"ROW_orphan_ports": [\n]\n}\n}\n\n')
                return data['data']

        return data['data']

    def _clean_cumulus_data(self, processed_data, _):
        """Populate the different portlists and counts"""

        mlagDualPortsCnt = 0
        mlagSinglePortsCnt = 0
        mlagErrorPortsCnt = 0
        mlagDualPorts = []
        mlagSinglePorts = []
        mlagErrorPorts = []

        for entry in processed_data:
            if entry['state']:
                entry['state'] = 'active'
            else:
                entry['state'] = 'inactive'
            mlagIfs = entry["mlagInterfacesList"]
            for mlagif in mlagIfs:
                if mlagIfs[mlagif]["status"] == "dual":
                    mlagDualPortsCnt += 1
                    mlagDualPorts.append(mlagif)
                elif mlagIfs[mlagif]["status"] == "single":
                    mlagSinglePortsCnt += 1
                    mlagSinglePorts.append(mlagif)
                elif (
                    mlagIfs[mlagif]["status"] == "errDisabled"
                    or mlagif["status"] == "protoDown"
                ):
                    mlagErrorPortsCnt += 1
                    mlagErrorPorts.append(mlagif)
            entry["mlagDualPortsList"] = mlagDualPorts
            entry["mlagSinglePortsList"] = mlagSinglePorts
            entry["mlagErrorPortsList"] = mlagErrorPorts
            entry["mlagSinglePortsCnt"] = mlagSinglePortsCnt
            entry["mlagDualPortsCnt"] = mlagDualPortsCnt
            entry["mlagErrorPortsCnt"] = mlagErrorPortsCnt
            del entry["mlagInterfacesList"]

        return processed_data

    def _clean_nxos_data(self, processed_data, _):
        """NXOS VPC data massaging"""

        mlagDualPorts = []
        mlagSinglePorts = []
        mlagErrorPorts = []

        if not processed_data:
            return processed_data

        for entry in processed_data:
            # systemID is a mandatory parameter
            domainid = entry.get('domainId', '')
            if not domainid or (domainid == 'not configured'):
                processed_data = []
                return processed_data

            mlagSinglePorts = list(filter(
                lambda x: x == '1',
                entry.get('_forwardViaPeerLinkList', []) or []))
            mlagErrorPorts = list(filter(
                lambda x: x not in ['consistent', 'success', 'not-applicable'],
                entry.get('_portConfigSanityList', []) or []))
            mlagDualPorts = entry.get('_portList', []) or []
            mlagDualPorts = list(filter(
                lambda x: x not in mlagSinglePorts and x not in mlagErrorPorts,
                mlagDualPorts))

            if entry.get('peerLinkStatus', '') in [1, "up"]:
                entry['peerLinkStatus'] = 'up'
            else:
                entry['peerLinkStatus'] = 'down'
            entry['peerLink'] = expand_nxos_ifname(entry['peerLink'])
            entry['peerAddress'] = entry.get('peerAddress', [])
            entry['mlagDualPortsList'] = [
                expand_nxos_ifname(x) for x in mlagDualPorts]
            entry['mlagDualPortsCnt'] = len(mlagDualPorts)
            entry['mlagSinglePortsList'] = [
                expand_nxos_ifname(x) for x in mlagSinglePorts]
            entry['mlagSinglePortsCnt'] = len(mlagSinglePorts)
            entry['mlagErrorPortsList'] = [
                expand_nxos_ifname(x) for x in mlagErrorPorts]
            entry['mlagErrorPortsCnt'] = len(mlagErrorPorts)
            entry['state'] = 'active' \
                if entry['state'].strip() in ['peer-ok',
                                              'peer adjacency formed ok'] \
                else 'dead'
            if entry['configSanity'] == "success":
                entry['configSanity'] = 'consistent'
            if entry['configSanity'] not in ['consistent', 'success']:
                if 'reason' in entry:
                    entry['configSanity'] = entry.get('_reason', '')

        return processed_data

    def _clean_eos_data(self, processed_data, _):
        '''EOS MLAG data massaging'''

        for entry in processed_data:
            # There's no MLAG without systemID
            if not entry['systemId']:
                return []

            entry['mlagDualPortsList'] = []
            entry['mlagSinglePortsList'] = []
            entry['mlagErrorPortsList'] = []

            for port_info in zip(entry.get('_localInterfaceList', []),
                                 entry.get('_linkStateList', [])):
                if port_info[1] == 'active-full':
                    entry['mlagDualPortsList'].append(port_info[0])
                elif port_info[1] == 'active-partial':
                    entry['mlagSinglePortsList'].append(port_info[0])
                elif port_info[1] in ['disabled', 'inactive']:
                    entry['mlagErrorPortsList'].append(port_info[0])

        return processed_data

    def _clean_routeros_data(self, processed_data, _):
        """RouterOS MLAG data massaging.

        Records are told apart by _entryType: 'cfg' (MLAG settings, per bridge
        from 7.22, the singleton interface/bridge/mlag before), 'bond'
        (/interface/bonding) and 'if' (/interface, for the peer-port status
        and the bridge MAC). No record is emitted when MLAG is not configured
        (no bridge or peer-port, or both 'none' as on a disabled CRS3xx).

        The operational state (mlag-state/mlag-active-role) is only provided
        by the POST-only monitor command. When the bridge record carries it,
        it is used; otherwise the state is inferred: 'active' when the
        peer-port is running, 'dead' when it is not. Bonds with an mlag-id
        are 'dual' when running and 'error' otherwise: the peer's view of a
        bond is not available, so 'single' ports cannot be told apart.
        """
        cfgs = [x for x in processed_data if x.get('_entryType') == 'cfg'
                and x.get('_mlBridge') not in (None, '', 'none')
                and x.get('_mlPeerPort') not in (None, '', 'none')]
        if not cfgs:
            return []
        cfg = cfgs[0]

        ifaces = {x['_ifName']: x for x in processed_data
                  if x.get('_entryType') == 'iface'}
        peer_if = ifaces.get(cfg['_mlPeerPort'], {})
        peer_up = routeros_bool(peer_if.get('_ifRunning'))

        mlag_state = str(cfg.get('_mlState') or '').lower()
        if not mlag_state:
            state = 'active' if peer_up else 'dead'
        elif mlag_state == 'connected':
            state = 'active'
        elif mlag_state == 'connecting':
            state = 'inactive'
        else:
            state = 'dead'

        role = str(cfg.get('_mlRole') or '').lower()
        dual, error = [], []
        for bond in processed_data:
            if bond.get('_entryType') != 'bond' or \
                    not bond.get('_bondMlagId'):
                continue
            if routeros_bool(bond.get('_bondDisabled')) or \
                    not routeros_bool(bond.get('_bondRunning')):
                error.append(bond['_bondName'])
            else:
                dual.append(bond['_bondName'])

        return [{
            'systemId': (cfg.get('_mlSystemId') or
                         ifaces.get(cfg['_mlBridge'], {}).get('_ifMac', '')),
            'state': state,
            'role': role if role in ('primary', 'secondary') else '',
            'peerLink': cfg['_mlPeerPort'],
            'peerLinkStatus': 'up' if peer_up else 'down',
            'mlagDualPortsList': dual,
            'mlagDualPortsCnt': len(dual),
            'mlagSinglePortsList': [],
            'mlagSinglePortsCnt': 0,
            'mlagErrorPortsList': error,
            'mlagErrorPortsCnt': len(error),
        }]

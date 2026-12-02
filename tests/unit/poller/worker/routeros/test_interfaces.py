import json

import pytest

from tests.unit.poller.worker.routeros.harness import run_service

TS_MS = 1_790_000_000_000


def _intf(ident, name, itype, **kw):
    rec = {'.id': ident, 'name': name, 'type': itype, 'running': 'true',
           'disabled': 'false', 'mtu': '1500', 'actual-mtu': '1500',
           'mac-address': 'AA:BB:CC:00:00:01', 'link-downs': '2'}
    rec.update(kw)
    return rec


def _write(tmp_path, **files):
    base = {
        'system_identity': {'name': 'rtr-a'},
        'system_resource': {'version': '7.20 (stable)'},
        'system_clock': {'gmt-offset': '-07:00'},
        'interface': [], 'ip_address': [], 'ipv6_address': [],
        'interface_vlan': [], 'interface_bridge_port': [],
        'interface_bonding': [], 'ip_vrf': [],
        'interface_bridge': [], 'interface_bridge_vlan': [],
    }
    base.update(files)
    for name, data in base.items():
        (tmp_path / f'{name}.json').write_text(json.dumps(data))


@pytest.fixture(name='recs')
def fixture_recs(tmp_path):
    _write(
        tmp_path,
        interface=[
            _intf('*1', 'ether1', 'ether', vrf='WAN',
                  **{'last-link-up-time': '2026-09-29 18:23:08',
                     'comment': 'uplink'}),
            _intf('*2', 'ether2', 'ether', running='false',
                  **{'last-link-down-time': '2026-09-29 18:20:18'}),
            _intf('*3', 'ether3', 'ether', disabled='true',
                  running='false'),
            _intf('*4', 'ether4', 'ether'),
            _intf('*5', 'ether5', 'ether'),
            _intf('*6', 'bridge1', 'bridge', mtu='auto'),
            _intf('*7', 'vlan10', 'vlan'),
            _intf('*8', 'lo', 'loopback',
                  **{'mac-address': '00:00:00:00:00:00'}),
            _intf('*9', 'wg0', 'wg', **{'mac-address': ''}),
            _intf('*A', 'pppoe1', 'pppoe-out', running='false'),
            _intf('*B', 'WAN', 'vrf'),
            _intf('*C', 'bond1', 'bond'),
            _intf('*D', 'ether6', 'ether'),
            _intf('*E', 'ether7', 'ether'),
        ],
        ip_address=[
            {'address': '192.0.2.1/24', 'interface': 'bridge1',
             'disabled': 'false', 'invalid': 'false', 'network': '192.0.2.0'},
            {'address': '192.0.2.99/24', 'interface': 'bridge1',
             'disabled': 'true', 'invalid': 'false', 'network': '192.0.2.0'},
            {'address': '198.51.100.1/24', 'interface': 'vlan10',
             'disabled': 'false', 'invalid': 'true',
             'network': '198.51.100.0'},
            {'address': '203.0.113.1/30', 'interface': 'ether1',
             'disabled': 'false', 'invalid': 'false',
             'network': '203.0.113.0'},
        ],
        ipv6_address=[
            {'address': '2001:db8::1/64', 'interface': 'bridge1',
             'disabled': 'false', 'invalid': 'false'},
            {'address': '2001:db8:1::1/64', 'interface': 'bridge1',
             'disabled': 'true', 'invalid': 'false'},
        ],
        interface_vlan=[{'name': 'vlan10', 'vlan-id': '10',
                         'interface': 'bridge1'}],
        interface_bridge_port=[
            {'interface': 'ether4', 'bridge': 'bridge1', 'disabled': 'false'},
            {'interface': 'ether5', 'bridge': '*DEAD', 'disabled': 'false'},
            {'interface': '*9999', 'bridge': 'bridge1', 'disabled': 'false'},
            {'interface': 'ether2', 'bridge': 'bridge1', 'disabled': 'true'},
        ],
        interface_bonding=[{'name': 'bond1', 'slaves': 'ether6,ether7'}],
        ip_vrf=[{'name': 'main', 'interfaces': 'all', 'disabled': 'false',
                 'builtin': 'true'},
                {'name': 'WAN', 'interfaces': 'ether3', 'disabled': 'false'}],
    )
    return {r['ifname']: r for r in run_service('interfaces', tmp_path,
                                                TS_MS)}


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_state_and_types(recs):
    assert len(recs) == 14
    assert recs['ether1']['type'] == 'ethernet'
    assert (recs['ether1']['state'], recs['ether1']['adminState']) == \
        ('up', 'up')
    # enabled, no carrier
    assert recs['ether2']['state'] == 'notConnected'
    assert (recs['ether3']['state'], recs['ether3']['adminState']) == \
        ('down', 'down')
    assert recs['pppoe1']['type'] == 'pppoe'
    assert recs['pppoe1']['state'] == 'down'   # logical: down, not notConn.
    assert recs['wg0']['type'] == 'tunnel'
    assert recs['lo']['type'] == 'loopback'
    assert recs['WAN']['type'] == 'vrf'
    assert recs['bond1']['type'] == 'bond'
    assert recs['ether1']['description'] == 'uplink'
    assert recs['ether1']['numChanges'] == 2
    assert recs['ether1']['macaddr'] == 'aa:bb:cc:00:00:01'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_speed_and_mtu(recs):
    assert recs['ether1']['speed'] == -1       # MISSING_SPEED
    assert recs['bond1']['speed'] == -1
    assert recs['vlan10']['speed'] == 0        # NO_SPEED
    assert recs['bridge1']['mtu'] == 1500      # from actual-mtu, mtu='auto'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_addresses_vlan_master(recs):
    assert recs['bridge1']['ipAddressList'] == ['192.0.2.1/24']
    assert recs['bridge1']['ip6AddressList'] == ['2001:db8::1/64']
    assert recs['vlan10']['ipAddressList'] == []        # invalid skipped
    assert recs['vlan10']['vlan'] == 10
    # bridge ports get the vendor-neutral 'bridge' master (as EOS/NXOS/
    # Cumulus), whatever the bridge is named; the path engine relies on it
    assert recs['ether4']['master'] == 'bridge'
    assert recs['bridge1']['master'] == ''
    # SVI stacked on the bridge keeps its vlan id and no master (Cumulus
    # vlanNN model)
    assert recs['vlan10']['master'] == ''
    assert recs['vlan10']['type'] == 'vlan'
    # disabled port entry / unresolvable ids are dropped
    assert recs['ether2']['master'] == ''
    assert recs['ether5']['master'] == ''
    assert recs['ether6']['master'] == 'bond1'
    assert recs['ether6']['type'] == 'bond_slave'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_vrf_master(recs):
    assert recs['ether1']['master'] == 'WAN'    # 'vrf' field (7.20)
    assert recs['ether3']['master'] == 'WAN'    # ip/vrf membership (7.15)
    assert recs['lo']['master'] == ''           # main == default


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_status_change_timestamp(recs):
    # 18:23:08 at -07:00 -> 01:23:08 UTC next day
    assert recs['ether1']['statusChangeTimestamp'] == 1790731388000
    assert recs['ether2']['statusChangeTimestamp'] == 1790731218000
    assert recs['ether4']['statusChangeTimestamp'] == 0


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_bridge_switchport_vlans(tmp_path):
    def port(name, bridge, pvid, frames='admit-all', **kw):
        return {'interface': name, 'bridge': bridge, 'disabled': 'false',
                'pvid': pvid, 'frame-types': frames, **kw}

    _write(
        tmp_path,
        interface=[_intf(f'*{i}', n, 'ether') for i, n in enumerate(
            ['e1', 'e2', 'e3', 'e4', 'e5', 'e6', 'e7'], start=1)] +
        [_intf('*20', 'br0', 'bridge'), _intf('*21', 'br1', 'bridge')],
        interface_bridge=[
            {'.id': '*20', 'name': 'br0', 'vlan-filtering': 'true'},
            {'.id': '*21', 'name': 'br1', 'vlan-filtering': 'false'}],
        interface_bridge_port=[
            port('e1', 'br0', '10', 'admit-only-untagged-and-priority-tagged'),
            port('e2', 'br0', '1'),                      # trunk, native 1
            port('e3', 'br0', '1', 'admit-only-vlan-tagged'),
            port('e4', 'br0', '1'),    # only in an unresolved '*XX' list
            port('e5', 'br1', '30'),                     # not filtering
            port('e6', '*20', '20'),                     # bridge by id
            port('e7', 'br0', '1', disabled='true'),
        ],
        interface_bridge_vlan=[
            {'bridge': 'br0', 'tagged': 'e2,e3,*7F', 'current-tagged': 'e2',
             'untagged': 'e1', 'vlan-ids': '10', 'disabled': 'false'},
            {'bridge': '*20', 'tagged': '', 'current-tagged': 'e6',
             'untagged': '', 'vlan-ids': '20', 'disabled': 'false'},
            {'bridge': 'br0', 'tagged': 'e4', 'current-tagged': '',
             'vlan-ids': '99', 'disabled': 'true'},
        ],
    )
    recs = {r['ifname']: r for r in run_service('interfaces', tmp_path,
                                                TS_MS)}
    assert (recs['e1']['portmode'], recs['e1']['vlan']) == ('access', 10)
    assert (recs['e2']['portmode'], recs['e2']['vlan']) == ('trunk', 1)
    # tagged-only trunk has no native vlan
    assert (recs['e3']['portmode'], recs['e3']['vlan']) == ('trunk', 0)
    # disabled bridge/vlan entry does not make a trunk
    assert (recs['e4']['portmode'], recs['e4']['vlan']) == ('access', 1)
    assert (recs['e6']['portmode'], recs['e6']['vlan']) == ('trunk', 20)
    # no vlan-filtering: no per-vlan forwarding, nothing reported
    assert recs['e5']['master'] == 'bridge'
    assert recs['e5']['portmode'] == ''
    assert recs['e5']['vlan'] == 0
    assert recs['e7']['portmode'] == ''


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ethernet_speed_from_monitor(tmp_path):
    def mon(name, status='link-ok', **kw):
        return {'name': name, 'status': status, **kw}

    _write(
        tmp_path,
        interface=[_intf(f'*{i}', n, 'ether') for i, n in enumerate(
            ['e1', 'e2', 'e3', 'e4', 'e5', 'sfp1', 'virt1', 'e9'], start=1)
        ] + [_intf('*20', 'bond1', 'bond'), _intf('*21', 'vlan5', 'vlan'),
             _intf('*22', 'e8', 'ether', running='false')],
        interface_bonding=[{'name': 'bond1', 'slaves': 'e3,e4,e8'}],
        interface_ethernet_monitor=[
            mon('e1', rate='1Gbps', **{'full-duplex': 'true'}),
            mon('e2', rate='100Mbps'),
            mon('e3', rate='10Gbps'),
            mon('e4', rate='2.5Gbps'),
            mon('e5', 'no-link'),
            mon('sfp1', rate='25Gbps', **{'sfp-module-present': 'true'}),
            # CHR virtual NIC: link without a rate
            mon('virt1', **{'full-duplex': 'false'}),
            mon('e8', 'no-link'),
            # e9 missing from the monitor reply
        ])
    recs = {r['ifname']: r for r in run_service('interfaces', tmp_path,
                                                TS_MS)}
    assert recs['e1']['speed'] == 1000
    assert recs['e2']['speed'] == 100
    assert recs['e4']['speed'] == 2500
    assert recs['sfp1']['speed'] == 25000
    assert recs['e5']['speed'] == -1        # no link: MISSING_SPEED
    assert recs['e9']['speed'] == -1
    assert recs['virt1']['speed'] == 0      # link, no rate: NO_SPEED
    # bond = sum of its up members
    assert recs['bond1']['speed'] == 12500
    assert recs['vlan5']['speed'] == 0


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_bond_of_virtual_members_speed(tmp_path):
    """EoIP bond members are virtual: NO_SPEED, and so is their bond. A
    bond whose physical members have no link stays MISSING_SPEED."""
    _write(
        tmp_path,
        interface=[
            _intf('*1', 'EoIP-TO-SITE-A-1', 'eoip'),
            _intf('*2', 'EoIP-TO-SITE-A-2', 'eoip', running='false'),
            _intf('*3', 'BO1-TO-SITE-A', 'bond'),
            _intf('*4', 'ether1', 'ether', running='false'),
            _intf('*5', 'vxlan10', 'vxlan'),
            _intf('*6', 'bond2', 'bond'),
            _intf('*7', 'ether2', 'ether'),
            _intf('*8', 'gre1', 'gre-tunnel'),
            _intf('*9', 'bond3', 'bond'),
        ],
        interface_bonding=[
            {'name': 'BO1-TO-SITE-A',
             'slaves': 'EoIP-TO-SITE-A-1,EoIP-TO-SITE-A-2'},
            {'name': 'bond2', 'slaves': 'ether1,vxlan10'},
            {'name': 'bond3', 'slaves': 'ether2,gre1'}],
        interface_ethernet_monitor=[
            {'name': 'ether1', 'status': 'no-link'},
            {'name': 'ether2', 'status': 'link-ok', 'rate': '1Gbps'}])
    recs = {r['ifname']: r for r in run_service('interfaces', tmp_path,
                                                TS_MS)}
    assert recs['EoIP-TO-SITE-A-1']['type'] == 'bond_slave'
    assert recs['EoIP-TO-SITE-A-1']['speed'] == 0
    assert recs['EoIP-TO-SITE-A-2']['speed'] == 0
    assert recs['BO1-TO-SITE-A']['speed'] == 0
    assert recs['vxlan10']['speed'] == 0
    # physical member without link: the member and its bond complain
    assert recs['ether1']['speed'] == -1
    assert recs['bond2']['speed'] == -1
    # only up physical members count
    assert recs['bond3']['speed'] == 1000
    assert recs['gre1']['speed'] == 0

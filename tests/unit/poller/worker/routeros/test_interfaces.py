import json

import pytest

from tests.integration.routeros.harness import run_service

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


@pytest.mark.service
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


@pytest.mark.service
def test_speed_and_mtu(recs):
    assert recs['ether1']['speed'] == -1       # MISSING_SPEED
    assert recs['bond1']['speed'] == -1
    assert recs['vlan10']['speed'] == 0        # NO_SPEED
    assert recs['bridge1']['mtu'] == 1500      # from actual-mtu, mtu='auto'


@pytest.mark.service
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


@pytest.mark.service
def test_vrf_master(recs):
    assert recs['ether1']['master'] == 'WAN'    # 'vrf' field (7.20)
    assert recs['ether3']['master'] == 'WAN'    # ip/vrf membership (7.15)
    assert recs['lo']['master'] == ''           # main == default


@pytest.mark.service
def test_status_change_timestamp(recs):
    # 18:23:08 at -07:00 -> 01:23:08 UTC next day
    assert recs['ether1']['statusChangeTimestamp'] == 1790731388000
    assert recs['ether2']['statusChangeTimestamp'] == 1790731218000
    assert recs['ether4']['statusChangeTimestamp'] == 0

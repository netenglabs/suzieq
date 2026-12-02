"""RouterOS lldp and arpnd service normalization tests (sanitized data)."""
import json

import pytest

from tests.unit.poller.worker.routeros.harness import run_service


def _write(tmp_path, files):
    files = dict(files)
    files['system_identity'] = {'name': 'rtr1'}
    files['system_resource'] = {'version': '7.20 (stable) 2025-09-29'}
    for name, data in files.items():
        (tmp_path / f'{name}.json').write_text(json.dumps(data))
    return tmp_path


NEIGHBORS = [
    # LLDP+CDP+MNDP on physical port behind a bridge
    {'.id': '*1', 'address': 'fe80::1', 'address4': '192.0.2.5',
     'discovered-by': 'cdp,lldp,mndp', 'identity': 'sw1.example.net',
     'interface': 'ether9,bridge', 'interface-name': 'bridge/ether23',
     'mac-address': '00:00:5E:00:53:01', 'platform': 'MikroTik',
     'system-description': 'MikroTik RouterOS 7.15 CRS328'},
    # same neighbor seen via CDP with another MAC and no description
    {'.id': '*2', 'discovered-by': 'cdp', 'identity': 'sw1.example.net',
     'interface': 'ether9,bridge', 'interface-name': 'bridge/ether23',
     'mac-address': '00:00:5E:00:53:02', 'platform': 'MikroTik',
     'version': '7.15'},
    # second MNDP peer on a VLAN interface, link-local only
    {'.id': '*3', 'address': 'fe80::2', 'discovered-by': 'mndp',
     'identity': 'sw2', 'interface': 'vlan10', 'platform': 'MikroTik',
     'interface-name': 'br0/ether2', 'mac-address': '00:00:5E:00:53:03',
     'version': '6.47 (long-term)'},
    # no identity, only a MAC (LLDP)
    {'.id': '*4', 'discovered-by': 'lldp', 'identity': '',
     'interface': 'ether7,bridge', 'mac-address': '00:00:5E:00:53:04'},
    # MNDP over a tunnel: nothing identifies the peer
    {'.id': '*5', 'address4': '198.51.100.2', 'discovered-by': 'mndp',
     'identity': '', 'interface': 'wg0'},
    # non-MikroTik port name containing a slash must be kept
    {'.id': '*6', 'address4': '192.0.2.9', 'discovered-by': 'cdp',
     'identity': 'cisco1', 'interface': 'ether3',
     'interface-name': 'GigabitEthernet1/0/1', 'platform': 'cisco WS-C',
     'mac-address': '00:00:5E:00:53:06'},
]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_lldp(tmp_path):
    recs = run_service('lldp', _write(tmp_path, {'ip_neighbor': NEIGHBORS}))
    by_if = {(r['ifname'], r['peerHostname']): r for r in recs}
    assert len(recs) == 4   # CDP dup merged, tunnel entry dropped
    r = by_if[('ether9', 'sw1.example.net')]
    assert r['peerIfname'] == 'ether23'
    assert r['subtype'] == 'interface name'
    assert r['mgmtIP'] == '192.0.2.5'
    assert r['peerMacaddr'] == '00:00:5e:00:53:01'
    assert r['description'].startswith('MikroTik RouterOS 7.15')
    r = by_if[('vlan10', 'sw2')]
    assert r['peerIfname'] == 'ether2' and r['mgmtIP'] == ''
    assert r['description'] == 'MikroTik 6.47 (long-term)'
    r = by_if[('ether7', '00:00:5e:00:53:04')]
    assert r['subtype'] == 'mac address' and r['peerIfname'] == '-'
    assert r['peerMacaddr'] == '00:00:5e:00:53:04'
    assert by_if[('ether3', 'cisco1')]['peerIfname'] == 'GigabitEthernet1/0/1'
    assert not any(k.startswith('_') for rec in recs for k in rec)


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_lldp_mndp_bridge_bond_port(tmp_path):
    """MNDP names a bond member behind a bridge as bridge/bond/port"""
    recs = run_service('lldp', _write(tmp_path, {'ip_neighbor': [
        {'.id': '*1', 'address4': '192.0.2.20', 'discovered-by': 'mndp',
         'identity': 'rtr2', 'interface': 'EoIP-TO-RTR2-1,BO1-TO-RTR2,br0',
         'interface-name': 'br0/BO1-TO-RTR1/EoIP-TO-RTR1-1',
         'mac-address': '02:00:5E:00:53:21', 'platform': 'MikroTik',
         'version': '7.19.6 (stable)'}]}))
    assert [(r['ifname'], r['peerIfname']) for r in recs] == \
        [('EoIP-TO-RTR2-1', 'EoIP-TO-RTR1-1')]


ARP = [
    {'.id': '*1', 'address': '192.0.2.10', 'interface': 'bridge',
     'mac-address': '00:00:5E:00:53:10', 'dynamic': 'true', 'invalid': 'false',
     'disabled': 'false', 'status': 'stale'},
    {'.id': '*2', 'address': '192.0.2.11', 'interface': 'bridge',
     'mac-address': '00:00:5E:00:53:11', 'dynamic': 'true', 'invalid': 'false',
     'disabled': 'false', 'status': 'permanent', 'dhcp': 'true'},
    {'.id': '*3', 'address': '192.0.2.12', 'interface': 'bridge',
     'dynamic': 'true', 'invalid': 'false', 'disabled': 'false',
     'status': 'failed'},
    {'.id': '*4', 'address': '192.0.2.13', 'interface': 'ether1',
     'mac-address': '00:00:5E:00:53:13', 'dynamic': 'false',
     'invalid': 'true', 'disabled': 'false'},
    {'.id': '*5', 'address': '192.0.2.14', 'interface': 'bridge',
     'mac-address': '00:00:5E:00:53:14', 'dynamic': 'false',
     'invalid': 'false', 'disabled': 'false', 'status': 'permanent'},
    {'.id': '*6', 'address': '192.0.2.15', 'interface': 'bridge',
     'mac-address': '00:00:5E:00:53:15', 'dynamic': 'true',
     'invalid': 'false', 'disabled': 'false', 'status': 'reachable'},
]
ND = [
    {'.id': '*1', 'address': 'fe80::1', 'interface': 'bridge',
     'mac-address': '00:00:5E:00:53:20', 'dynamic': 'true',
     'disabled': 'false', 'status': 'stale'},
    {'.id': '*2', 'address': 'fe80::2', 'interface': 'bridge',
     'dynamic': 'true', 'disabled': 'false', 'status': ''},
    {'.id': '*3', 'address': '2001:db8::3', 'interface': 'bridge',
     'mac-address': '00:00:5E:00:53:23', 'status': 'delay'},
]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_arpnd(tmp_path):
    recs = run_service('arpnd', _write(
        tmp_path, {'ip_arp': ARP, 'ipv6_neighbor': ND}))
    assert len(recs) == 9
    st = {(r['ipAddress'], r['oif']): r for r in recs}
    assert st[('192.0.2.10', 'bridge')]['state'] == 'reachable'
    assert st[('192.0.2.10', 'bridge')]['macaddr'] == '00:00:5e:00:53:10'
    assert st[('192.0.2.11', 'bridge')]['state'] == 'permanent'
    assert st[('192.0.2.12', 'bridge')]['state'] == 'failed'
    assert st[('192.0.2.12', 'bridge')]['macaddr'] == '00:00:00:00:00:00'
    assert st[('192.0.2.13', 'ether1')]['state'] == 'failed'   # invalid
    assert st[('192.0.2.14', 'bridge')]['state'] == 'permanent'
    assert st[('192.0.2.15', 'bridge')]['state'] == 'reachable'
    assert st[('fe80::1', 'bridge')]['state'] == 'reachable'
    assert st[('fe80::2', 'bridge')]['state'] == 'failed'
    assert st[('2001:db8::3', 'bridge')]['state'] == 'reachable'
    assert all(r['remote'] is False for r in recs)
    assert not any(k.startswith('_') for rec in recs for k in rec)

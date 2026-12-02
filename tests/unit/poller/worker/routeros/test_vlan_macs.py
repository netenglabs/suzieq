import json

import pytest

from tests.unit.poller.worker.routeros.harness import run_service

TS_MS = 1_790_000_000_000


def _write(tmp_path, files):
    base = {
        'system_identity': {'name': 'sw-a'},
        'system_resource': {'version': '7.15.2 (stable)'},
        'interface_bridge': [],
        'interface_bridge_vlan': [],
        'interface_vlan': [],
        'interface_bridge_host': [],
    }
    base.update(files)
    for name, data in base.items():
        (tmp_path / f'{name}.json').write_text(json.dumps(data))


def _bvlan(bridge, ids, cur_t='', cur_u='', tagged='', untagged='', **kw):
    row = {'bridge': bridge, 'vlan-ids': ids, 'current-tagged': cur_t,
           'current-untagged': cur_u, 'tagged': tagged,
           'untagged': untagged, 'disabled': 'false'}
    row.update(kw)
    return row


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_vlan_bridge_filtering_ranges_and_current(tmp_path):
    _write(tmp_path, {
        'interface_bridge': [
            {'.id': '*1', 'name': 'br0', 'vlan-filtering': 'true'},
            {'.id': '*2', 'name': 'br1', 'vlan-filtering': 'false'}],
        'interface_bridge_vlan': [
            _bvlan('br0', '10,20-22', cur_t='br0,ether1',
                   cur_u='ether2', tagged='br0,ether1,ether3',
                   untagged='ether2'),
            # dynamic pvid row
            _bvlan('br0', '1', cur_u='br0,ether2', untagged='br0,ether2',
                   dynamic='true', comment='added by pvid'),
            # bridge without filtering: ignored
            _bvlan('br1', '99', cur_t='ether5', tagged='ether5'),
            # dangling bridge id: ignored
            _bvlan('*E', '100', tagged='*E,ether9'),
        ],
    })
    recs = {r['vlan']: r for r in run_service('vlan', tmp_path, TS_MS)}
    assert sorted(recs) == [1, 10, 20, 21, 22]
    assert recs[10]['vlanName'] == 'vlan10'
    assert recs[10]['state'] == 'active'
    # operational lists win over configured (ether3 not present)
    # the bridge itself is not listed as a member (as for Cumulus)
    assert recs[10]['interfaces'] == ['ether1', 'ether2']
    assert recs[1]['interfaces'] == ['ether2']


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_vlan_interfaces_without_filtering(tmp_path):
    _write(tmp_path, {
        'interface_bridge': [
            {'.id': '*1', 'name': 'br0', 'vlan-filtering': 'false'}],
        'interface_bridge_vlan': [_bvlan('br0', '5', cur_t='ether1')],
        'interface_vlan': [
            {'name': 'svi5', 'vlan-id': '5', 'interface': 'br0',
             'disabled': 'false'},
            {'name': 'ether2.7', 'vlan-id': '7', 'interface': 'ether2',
             'disabled': 'true'}],
    })
    recs = {r['vlan']: r for r in run_service('vlan', tmp_path, TS_MS)}
    assert sorted(recs) == [5, 7]
    assert recs[5]['interfaces'] == ['svi5']
    assert recs[5]['state'] == 'active'
    assert recs[7]['state'] == 'suspended'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_vlan_bridge_without_filtering_emits_nothing(tmp_path):
    _write(tmp_path, {
        'interface_bridge': [
            {'.id': '*1', 'name': 'br0', 'vlan-filtering': 'false'}]})
    assert run_service('vlan', tmp_path, TS_MS) == []


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_macs_flags_and_vlan(tmp_path):
    _write(tmp_path, {'interface_bridge_host': [
        {'mac-address': '02:00:00:AA:BB:01', 'on-interface': 'br0',
         'local': 'true', 'dynamic': 'true', 'external': 'false'},
        {'mac-address': '02:00:00:AA:BB:02', 'on-interface': 'ether1',
         'local': 'false', 'dynamic': 'true', 'external': 'true',
         'vid': '10'},
        {'mac-address': '02:00:00:AA:BB:03', 'on-interface': 'ether2',
         'local': 'false', 'dynamic': 'false', 'external': 'false',
         'vid': '20'},
        {'mac-address': '02:00:00:AA:BB:04', 'on-interface': 'ether3',
         'local': 'false', 'dynamic': 'true', 'invalid': 'true'},
    ]})
    recs = {r['macaddr']: r for r in run_service('macs', tmp_path, TS_MS)}
    assert len(recs) == 3
    own = recs['02:00:00:aa:bb:01']
    assert (own['flags'], own['vlan'], own['oif']) == ('permanent', 0, 'br0')
    dyn = recs['02:00:00:aa:bb:02']
    assert (dyn['flags'], dyn['vlan'], dyn['oif']) == ('dynamic', 10,
                                                       'ether1')
    assert recs['02:00:00:aa:bb:03']['flags'] == 'static'
    assert recs['02:00:00:aa:bb:03']['mackey'] == '20-ether2'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_macs_vxlan_remote_ip(tmp_path):
    """VXLAN-learned hosts carry the VTEP as remote-ip (7.19); older
    releases used remote-address"""
    _write(tmp_path, {'interface_bridge_host': [
        {'.id': '*274EF', 'bridge': 'br0', 'disabled': 'false',
         'dynamic': 'true', 'external': 'false', 'interface': 'vxlan500',
         'invalid': 'false', 'local': 'false',
         'mac-address': '02:00:00:AA:BB:10', 'on-interface': 'vxlan500',
         'remote-ip': '192.0.2.13', 'vid': '1'},
        {'mac-address': '02:00:00:AA:BB:11', 'on-interface': 'vxlan500',
         'local': 'false', 'dynamic': 'true',
         'remote-address': '192.0.2.14', 'vid': '1'},
    ]})
    recs = {r['macaddr']: r for r in run_service('macs', tmp_path, TS_MS)}
    new = recs['02:00:00:aa:bb:10']
    assert (new['remoteVtepIp'], new['flags']) == ('192.0.2.13', 'remote')
    assert recs['02:00:00:aa:bb:11']['remoteVtepIp'] == '192.0.2.14'
    assert not any(k.startswith('_') for r in recs.values() for k in r)

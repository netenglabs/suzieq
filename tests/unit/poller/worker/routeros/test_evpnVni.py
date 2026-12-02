import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write

FILES = {
    'interface/vxlan': [
        {'name': 'vxlan10', 'vni': '10010', 'local-address': '192.0.2.1',
         'bridge': 'bridge', 'bridge-pvid': '10', 'running': 'true',
         'disabled': 'false'},
        {'name': 'vxlan20', 'vni': '10020', 'local-address': '192.0.2.1',
         'group': '239.1.1.1', 'running': 'false', 'disabled': 'false'},
        {'name': 'vxlan-static', 'vni': '99', 'running': 'true',
         'disabled': 'false'},
    ],
    'interface/vxlan/vteps': [
        {'interface': 'vxlan10', 'remote-ip': '192.0.2.2'}],
    'interface/vxlan/fdb': [
        {'interface': 'vxlan10', 'remote-ip': '192.0.2.2',
         'mac-address': '00:00:00:00:00:00'},
        {'interface': 'vxlan10', 'remote-ip': '192.0.2.3',
         'mac-address': 'AA:BB:CC:00:00:01'}],
    'routing/bgp/evpn': [
        {'name': 'evpn1', 'instance': 'bgp-evpn', 'vni': '10010,10020',
         'disabled': 'false'},
        {'name': 'evpn-off', 'instance': 'bgp-evpn', 'vni': '99',
         'disabled': 'true'}],
    'interface/bridge/vlan': [
        {'bridge': 'bridge', 'vlan-ids': '20', 'tagged': 'bridge,vxlan20',
         'current-tagged': 'bridge,vxlan20', 'disabled': 'false'}],
}


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_evpnvni_l2_vnis(tmp_path):
    write(tmp_path, FILES)
    recs = {r['vni']: r for r in run_service('evpnVni', tmp_path)}
    # the static VXLAN and the disabled EVPN entry are not EVPN VNIs
    assert sorted(recs) == [10010, 10020]
    r = recs[10010]
    assert (r['type'], r['ifname'], r['state'], r['vlan'], r['vrf']) == \
        ('L2', 'vxlan10', 'up', 10, '')
    assert r['priVtepIp'] == '192.0.2.1'
    assert r['remoteVtepList'] == ['192.0.2.2', '192.0.2.3']
    assert (r['replicationType'], r['mcastGroup']) == \
        ('ingressBGP', '0.0.0.0')
    assert not [k for k in r if k.startswith('_')]
    r = recs[10020]
    assert (r['state'], r['vlan'], r['remoteVtepList']) == ('down', 20, [])
    assert (r['replicationType'], r['mcastGroup']) == \
        ('multicast', '239.1.1.1')


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_evpnvni_evpn_vrf_and_range(tmp_path):
    files = dict(FILES)
    files['routing/bgp/evpn'] = [
        {'name': 'e', 'vni': '10000-10015', 'vrf': 'tenant1',
         'disabled': 'false'}]
    write(tmp_path, files)
    recs = run_service('evpnVni', tmp_path)
    assert [(r['vni'], r['vrf']) for r in recs] == [(10010, 'tenant1')]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_evpnvni_empty_menus(tmp_path):
    # RB3011 on 7.20: all menus exist but are empty
    write(tmp_path, {k: [] for k in FILES})
    assert run_service('evpnVni', tmp_path) == []


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_evpnvni_old_version_menus_empty(tmp_path):
    # 7.15: routing/bgp/evpn does not exist; the node turns that answer into
    # an empty list
    files = {k: [] for k in FILES}
    files['interface/vxlan'] = FILES['interface/vxlan']
    write(tmp_path, files, version='7.15.2 (stable)')
    assert run_service('evpnVni', tmp_path) == []

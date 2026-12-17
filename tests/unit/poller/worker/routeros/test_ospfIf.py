import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfif_passive(tmp_path):
    write(tmp_path, {
        'routing/ospf/interface': [{
            '.id': '*1', 'address': '192.0.2.1%bridge', 'area': 'backbone',
            'cost': '1', 'dead-interval': '40s', 'hello-interval': '10s',
            'network-type': 'broadcast', 'state': 'passive',
            'retransmit-interval': '5s', 'use-bfd': 'false'}],
        'routing/ospf/instance': [{'name': 'Main', 'router-id': '192.0.2.9',
                                   'version': '2', 'vrf': 'main'}],
        'routing/ospf/area': [{'name': 'backbone', 'area-id': '0.0.0.0',
                               'instance': 'Main'}],
        'routing/ospf/neighbor': [],
        'routing/id': [],
        'ip/address': [
            {'.id': '*1', 'address': '192.0.2.1/24', 'interface': 'bridge'},
            {'.id': '*2', 'address': '192.0.2.1/30', 'interface': 'ether1'}],
    })
    recs = run_service('ospfIf', tmp_path)
    assert len(recs) == 1
    r = recs[0]
    assert (r['ifname'], r['ipAddress'], r['vrf'], r['area']) == \
        ('bridge', '192.0.2.1/24', 'default', '0.0.0.0')
    assert r['maskLen'] == 24
    assert r['routerId'] == '192.0.2.9' and r['passive'] is True
    assert (r['helloTime'], r['deadTime'], r['retxTime'], r['cost']) == \
        (10, 40, 5, 1)
    assert r['networkType'] == 'broadcast' and r['nbrCount'] == 0
    assert not [k for k in r if k.startswith('_')]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfif_address_without_ip_record(tmp_path):
    write(tmp_path, {
        'routing/ospf/interface': [{
            '.id': '*1', 'address': '192.0.2.1%bridge', 'area': 'backbone',
            'state': 'dr'}],
        'routing/ospf/instance': [],
        'routing/ospf/area': [],
        'routing/ospf/neighbor': [],
        'routing/id': [],
        'ip/address': [],
    })
    recs = run_service('ospfIf', tmp_path)
    assert (recs[0]['ipAddress'], recs[0]['maskLen']) == ('192.0.2.1', 0)


def _real(tmp_path):
    """Shaped like a production router: two instances (v2 + v3), interface
    and neighbor rows without instance/interface fields, router-id given as
    the name of a /routing/id entry, point-to-point and broadcast links"""
    write(tmp_path, {
        'routing/ospf/instance': [
            {'name': 'DEFAULT-v2', 'router-id': 'MAIN_RID',
             'version': '2', 'vrf': 'main'},
            {'name': 'DEFAULT-V3', 'router-id': 'MAIN_RID',
             'version': '3', 'vrf': 'main'}],
        'routing/id': [
            {'.id': '*0', 'name': 'main', 'dynamic-id': '192.0.2.200'},
            {'.id': '*400', 'name': 'MAIN_RID', 'id': '192.0.2.9'}],
        'routing/ospf/area': [
            {'name': 'backbone', 'area-id': '0.0.0.0',
             'instance': 'DEFAULT-v2'},
            {'name': 'backbone-v3', 'area-id': '0.0.0.0',
             'instance': 'DEFAULT-V3'}],
        'routing/ospf/interface': [
            {'address': '192.0.2.9%loopback', 'area': 'backbone',
             'cost': '1', 'network-type': 'broadcast', 'state': 'passive',
             'dead-interval': '40s', 'hello-interval': '10s',
             'retransmit-interval': '5s'},
            {'address': '198.51.100.1%ether1', 'area': 'backbone',
             'cost': '100', 'network-type': 'ptp', 'state': 'ptp',
             'dead-interval': '40s', 'hello-interval': '10s',
             'retransmit-interval': '5s'},
            {'address': '198.51.100.9%ether2', 'area': 'backbone',
             'cost': '10', 'network-type': 'broadcast', 'state': 'bdr',
             'dr': '198.51.100.13', 'priority': '128',
             'dead-interval': '15s', 'hello-interval': '5s',
             'retransmit-interval': '3s'},
            {'address': 'fe80::1%ether1', 'area': 'backbone-v3',
             'cost': '100', 'network-type': 'ptp', 'state': 'ptp'}],
        'routing/ospf/neighbor': [
            {'address': '198.51.100.13', 'area': 'backbone',
             'instance': 'DEFAULT-v2', 'router-id': '192.0.2.3',
             'state': 'Full', 'adjacency': '4d14h15m35s',
             'state-changes': '6'},
            {'address': '198.51.100.2', 'area': 'backbone',
             'instance': 'DEFAULT-v2', 'router-id': '192.0.2.3',
             'state': 'Full', 'adjacency': '6w4d2h59m2s',
             'state-changes': '5'},
            {'address': 'fe80::2%ether1', 'area': 'backbone-v3',
             'instance': 'DEFAULT-V3', 'router-id': '192.0.2.3',
             'state': 'Full', 'adjacency': '1h', 'state-changes': '1'}],
        'ip/address': [
            {'address': '192.0.2.9/32', 'interface': 'loopback'},
            {'address': '198.51.100.1/30', 'interface': 'ether1'},
            {'address': '198.51.100.9/29', 'interface': 'ether2'}],
    })


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfif_real_shape_v3_skipped_ids_resolved(tmp_path):
    _real(tmp_path)
    recs = {r['ifname']: r for r in run_service('ospfIf', tmp_path)}
    # the OSPFv3 interface (fe80::1%ether1) is not reported
    assert set(recs) == {'loopback', 'ether1', 'ether2'}
    assert all(r['routerId'] == '192.0.2.9' for r in recs.values())
    assert all(r['instance'] == 'DEFAULT-v2' for r in recs.values())
    assert recs['loopback']['passive'] is True
    assert recs['loopback']['networkType'] == 'loopback'
    assert recs['ether1']['networkType'] == 'p2p'
    assert recs['ether1']['ipAddress'] == '198.51.100.1/30'
    assert recs['ether2']['state'] == 'up' and recs['ether2']['cost'] == 10
    assert (recs['ether2']['helloTime'], recs['ether2']['deadTime']) == (5, 15)
    assert [recs[i]['nbrCount'] for i in ('loopback', 'ether1', 'ether2')] \
        == [0, 1, 1]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfif_passive_host_address_not_named_loopback(tmp_path):
    """A passive /32 that isn't a loopback (e.g. a PPPoE client address)
    keeps its RouterOS network type"""
    write(tmp_path, {
        'routing/ospf/instance': [
            {'name': 'v2', 'router-id': '192.0.2.9', 'version': '2',
             'vrf': 'main'}],
        'routing/ospf/area': [
            {'name': 'backbone', 'area-id': '0.0.0.0', 'instance': 'v2'}],
        'routing/ospf/interface': [
            {'address': '203.0.113.7%pppoe-out1', 'area': 'backbone',
             'cost': '1', 'network-type': 'ptp', 'state': 'passive'},
            {'address': '192.0.2.9%lo-ospf', 'area': 'backbone',
             'cost': '1', 'network-type': 'broadcast', 'state': 'passive'}],
        'routing/ospf/neighbor': [],
        'routing/id': [],
        'ip/address': [
            {'address': '203.0.113.7/32', 'interface': 'pppoe-out1'},
            {'address': '192.0.2.9/32', 'interface': 'lo-ospf'}],
    })
    recs = {r['ifname']: r for r in run_service('ospfIf', tmp_path)}
    assert recs['pppoe-out1']['networkType'] == 'p2p'
    assert recs['lo-ospf']['networkType'] == 'loopback'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfif_one_row_per_port(tmp_path):
    """RouterOS lists one OSPF interface per address (here three /32s on
    the loopback, two addresses on a link): one row per port, with the
    lowest active address as ipAddress"""
    def oif(addr, state, ntype='broadcast'):
        return {'address': addr, 'area': 'backbone', 'cost': '1',
                'network-type': ntype, 'state': state, 'dynamic': 'true',
                'dead-interval': '40s', 'hello-interval': '10s',
                'retransmit-interval': '5s'}
    write(tmp_path, {
        'routing/ospf/interface': [
            oif('192.0.2.9%loopback', 'passive'),
            oif('198.51.100.5%loopback', 'passive'),
            oif('192.0.2.7%loopback', 'passive'),
            oif('203.0.113.1%ether1', 'passive'),
            oif('203.0.113.9%ether1', 'dr'),
        ],
        'routing/ospf/instance': [{'name': 'v2', 'router-id': '192.0.2.7',
                                   'version': '2', 'vrf': 'main'}],
        'routing/ospf/area': [{'name': 'backbone', 'area-id': '0.0.0.0',
                               'instance': 'v2'}],
        'routing/ospf/neighbor': [],
        'routing/id': [],
        'ip/address': [
            {'address': '192.0.2.7/32', 'interface': 'loopback'},
            {'address': '192.0.2.9/32', 'interface': 'loopback'},
            {'address': '198.51.100.5/32', 'interface': 'loopback'},
            {'address': '203.0.113.1/29', 'interface': 'ether1'},
            {'address': '203.0.113.9/29', 'interface': 'ether1'}],
    })
    recs = {r['ifname']: r for r in run_service('ospfIf', tmp_path)}
    assert len(recs) == 2
    assert recs['loopback']['ipAddress'] == '192.0.2.7/32'
    assert recs['loopback']['passive'] is True
    assert recs['loopback']['networkType'] == 'loopback'
    # the active address wins over a lower passive one
    assert recs['ether1']['ipAddress'] == '203.0.113.9/29'
    assert recs['ether1']['passive'] is False

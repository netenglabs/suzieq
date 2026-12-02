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
        'ip/address': [],
    })
    recs = run_service('ospfIf', tmp_path)
    assert (recs[0]['ipAddress'], recs[0]['maskLen']) == ('192.0.2.1', 0)

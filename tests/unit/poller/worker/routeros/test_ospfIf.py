import pytest

from tests.integration.routeros.harness import run_service
from tests.unit.poller.worker.routeros._fx import write


@pytest.mark.service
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
    })
    recs = run_service('ospfIf', tmp_path)
    assert len(recs) == 1
    r = recs[0]
    assert (r['ifname'], r['ipAddress'], r['vrf'], r['area']) == \
        ('bridge', '192.0.2.1', 'default', '0.0.0.0')
    assert r['routerId'] == '192.0.2.9' and r['passive'] is True
    assert (r['helloTime'], r['deadTime'], r['retxTime'], r['cost']) == \
        (10, 40, 5, 1)
    assert r['networkType'] == 'broadcast' and r['nbrCount'] == 0
    assert not [k for k in r if k.startswith('_')]

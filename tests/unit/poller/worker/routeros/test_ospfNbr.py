import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write


# Neighbor field names come from MikroTik docs only: untested hypothesis.
@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfnbr_docs_fields(tmp_path):
    write(tmp_path, {
        'routing/ospf/neighbor': [{
            'instance': 'Main', 'area': 'backbone', 'interface': 'ether1',
            'address': '192.0.2.2', 'router-id': '192.0.2.2',
            'priority': '1', 'state': 'Full', 'state-changes': '4',
            'ls-retransmits': '0', 'adjacency': '1h'}],
        'routing/ospf/instance': [{'name': 'Main', 'router-id': '192.0.2.9',
                                   'version': '2', 'vrf': 'main'}],
        'routing/ospf/area': [{'name': 'backbone', 'area-id': '0.0.0.0',
                               'instance': 'Main'}],
    })
    recs = run_service('ospfNbr', tmp_path)
    assert len(recs) == 1
    r = recs[0]
    assert (r['ifname'], r['peerIP'], r['peerRouterId'], r['state']) == \
        ('ether1', '192.0.2.2', '192.0.2.2', 'full')
    assert (r['vrf'], r['area'], r['numChanges']) == ('default', '0.0.0.0', 4)
    assert r['lastUpTime'] == 1_790_000_000_000 - 3600 * 1000
    assert not [k for k in r if k.startswith('_')]

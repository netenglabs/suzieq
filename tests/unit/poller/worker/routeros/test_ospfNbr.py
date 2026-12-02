import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.test_ospfIf import _real
from tests.unit.poller.worker.routeros.utils import write


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfnbr_real_shape(tmp_path):
    """Neighbor rows have no interface field; ifname is found from the
    interface subnets. OSPFv3 neighbors are not reported."""
    _real(tmp_path)
    recs = {r['peerIP']: r for r in run_service('ospfNbr', tmp_path)}
    assert set(recs) == {'198.51.100.13', '198.51.100.2'}
    bcast, ptp = recs['198.51.100.13'], recs['198.51.100.2']
    assert (bcast['ifname'], ptp['ifname']) == ('ether2', 'ether1')
    assert bcast['state'] == 'full' and bcast['peerRouterId'] == '192.0.2.3'
    assert (bcast['vrf'], bcast['area'], bcast['numChanges']) == \
        ('default', '0.0.0.0', 6)
    assert bcast['instance'] == 'DEFAULT-v2'
    up = 1_790_000_000_000 - (4 * 86400 + 14 * 3600 + 15 * 60 + 35) * 1000
    assert bcast['lastUpTime'] == up and bcast['lastChangeTime'] == up
    assert bcast['nbrPrio'] == 0
    assert not [k for k in bcast if k.startswith('_')]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ospfnbr_not_full_has_no_uptime(tmp_path):
    _real(tmp_path)
    write(tmp_path, {
        'routing/ospf/neighbor': [
            {'address': '198.51.100.2', 'area': 'backbone',
             'instance': 'DEFAULT-v2', 'router-id': '192.0.2.3',
             'state': 'ExStart', 'adjacency': '5s', 'state-changes': '1'}],
        'routing/ospf/instance': [
            {'name': 'DEFAULT-v2', 'router-id': '192.0.2.9',
             'version': '2', 'vrf': 'main'}],
        'routing/ospf/area': [], 'routing/ospf/interface': [],
        'routing/id': [], 'ip/address': []})
    [rec] = run_service('ospfNbr', tmp_path)
    assert rec['state'] == 'exstart' and rec['lastUpTime'] == 0
    assert rec['ifname'] == ''

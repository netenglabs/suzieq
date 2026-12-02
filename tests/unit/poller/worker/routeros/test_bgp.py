import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write


def _conn(name, addr, **kw):
    rec = {'.id': '*1', 'name': name, 'remote.address': addr,
           'remote.as': '64500', 'as': '64496', 'afi': 'ip',
           'routing-table': 'main', 'vrf': 'main', 'disabled': 'false',
           'inactive': 'true', 'local.role': 'ebgp'}
    rec.update(kw)
    return rec


def _run(tmp_path, conns, sessions):
    write(tmp_path, {'routing/bgp/connection': conns,
                     'routing/bgp/session': sessions})
    return {r['peer']: r for r in run_service('bgp', tmp_path)}


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_bgp_down_and_disabled(tmp_path):
    recs = _run(tmp_path, [
        _conn('a', '192.0.2.1/32'),
        _conn('b', '2001:db8::1/128', afi='ipv6', disabled='true'),
    ], [])
    assert len(recs) == 2
    a = recs['192.0.2.1']
    assert (a['state'], a['afi'], a['safi'], a['vrf']) == \
        ('NotEstd', '', '', 'default')
    assert (a['asn'], a['peerAsn']) == (64496, 64500)
    assert recs['2001:db8::1']['state'] == 'adminDown'


# Session field names come from MikroTik docs, not real data:
# untested hypothesis.
@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_bgp_established_session_hypothesis(tmp_path):
    _run(tmp_path, [
        _conn('a', '192.0.2.1/32', afi='ip,ipv6', vrf='red',
              **{'routing-table': 'red'}),
    ], [{'name': 'a-1', 'remote.address': '192.0.2.1',
         'remote.as': '64500', 'local.as': '64496',
         'local.address': '192.0.2.2', 'remote.id': '192.0.2.1',
         'local.id': '192.0.2.2', 'established': 'true',
         'uptime': '1h', 'prefix-count': '5', 'hold-time': '3m',
         'keepalive-time': '1m'}])
    rows = run_service('bgp', tmp_path)
    assert len(rows) == 2
    assert {(r['afi'], r['safi']) for r in rows} == \
        {('ipv4', 'unicast'), ('ipv6', 'unicast')}
    r = rows[0]
    assert r['state'] == 'Established' and r['vrf'] == 'red'
    assert r['peerRouterId'] == '192.0.2.1' and r['holdTime'] == 180
    assert r['keepaliveTime'] == 60
    assert r['estdTime'] == 1_790_000_000_000 - 3600 * 1000

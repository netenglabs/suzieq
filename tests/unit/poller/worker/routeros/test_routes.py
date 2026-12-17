import json

import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write


def _r(dst, gw='', imm='', table='main', **kw):
    rec = {'.id': '*' + dst, 'dst-address': dst, 'gateway': gw,
           'immediate-gw': imm, 'routing-table': table, 'distance': '1',
           'inactive': 'false', 'active': 'true'}
    rec.update(kw)
    return rec


@pytest.fixture
def routes(tmp_path):
    (tmp_path / 'system_identity.json').write_text(json.dumps({'name': 'r1'}))
    (tmp_path / 'system_resource.json').write_text(
        json.dumps({'version': '7.20 (stable)'}))
    v4 = [
        _r('0.0.0.0/0', '192.0.2.1@WAN', '192.0.2.1%ether1', 'WAN',
           distance='5', dhcp='true'),
        _r('0.0.0.0/0', '198.51.100.1', '198.51.100.1%ether2',
           static='true'),
        _r('198.51.100.0/24', 'ether2', 'ether2', distance='0',
           connect='true'),
        _r('203.0.113.0/24', 'ether3', 'ether3', distance='0',
           connect='true'),
        _r('203.0.113.0/24', 'ether4', 'ether4', distance='0',
           connect='true'),
        _r('10.0.0.0/8', static='true', blackhole=''),
        _r('10.9.0.0/16', 'ether9', '', static='true', active='false',
           inactive='true'),
        _r('10.8.0.0/16', 'ether9', 'ether9', static='true',
           disabled='true', **{'active': 'false'}),
        _r('10.7.0.0/16', '192.0.2.9', '192.0.2.9%ether1', bgp='true',
           distance='20'),
    ]
    v6 = [
        _r('2001:db8::/32', 'fe80::1%ether1', 'fe80::1%ether1',
           dhcp='true'),
        _r('fe80::%bridge/64', 'bridge', 'bridge', distance='0',
           connect='true'),
        _r('fe80::%ether1/64', 'ether1', 'ether1', distance='0',
           connect='true'),
        _r('2001:db8:1::/48', table='*402', static='true',
           unreachable=''),
        _r('2001:db8:2::/48', static='true', prohibit=''),
    ]
    (tmp_path / 'ip_route.json').write_text(json.dumps(v4))
    (tmp_path / 'ipv6_route.json').write_text(json.dumps(v6))
    recs = run_service('routes', tmp_path)
    return {(r['vrf'], r['prefix']): r for r in recs}


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_routes_vrf_protocol_nexthop(routes):
    assert len(routes) == 10
    dflt = routes[('default', '0.0.0.0/0')]
    assert dflt['protocol'] == 'static' and dflt['preference'] == 1
    assert dflt['nexthopIps'] == ['198.51.100.1']
    assert dflt['oifs'] == ['ether2'] and dflt['ipvers'] == 4
    wan = routes[('WAN', '0.0.0.0/0')]
    assert wan['protocol'] == 'dhcp' and wan['preference'] == 5
    assert wan['nexthopIps'] == ['192.0.2.1'] and wan['oifs'] == ['ether1']
    conn = routes[('default', '198.51.100.0/24')]
    assert conn['protocol'] == 'connected'
    assert conn['nexthopIps'] == [''] and conn['oifs'] == ['ether2']
    assert conn['action'] == 'forward' and conn['active'] is True


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_routes_inactive_dropped_and_merge(routes):
    assert ('default', '10.9.0.0/16') not in routes
    assert ('default', '10.8.0.0/16') not in routes
    multi = routes[('default', '203.0.113.0/24')]
    assert multi['oifs'] == ['ether3', 'ether4']
    assert multi['weights'] == [1, 1]
    ll = routes[('default', 'fe80::/64')]
    assert sorted(ll['oifs']) == ['bridge', 'ether1'] and ll['ipvers'] == 6


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_routes_actions_metric_and_ids(routes):
    bh = routes[('default', '10.0.0.0/8')]
    # SuzieQ action vocabulary; the RouterOS route type stays as the oif
    assert bh['action'] == 'drop' and bh['oifs'] == ['blackhole']
    unr = routes[('*402', '2001:db8:1::/48')]
    assert unr['action'] == 'reject' and unr['ipvers'] == 6
    assert unr['oifs'] == ['unreachable']
    pro = routes[('default', '2001:db8:2::/48')]
    assert pro['action'] == 'reject' and pro['oifs'] == ['prohibit']
    bgp = routes[('default', '10.7.0.0/16')]
    assert bgp['protocol'] == 'bgp'
    assert bgp['preference'] == 20
    v6 = routes[('default', '2001:db8::/32')]
    assert v6['nexthopIps'] == ['fe80::1'] and v6['oifs'] == ['ether1']


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_routes_protocol_flags_real_shape(tmp_path):
    """Real REST rows carry protocol flags as 'true' and no attributes"""
    write(tmp_path, {
        'ip/route': [
            _r('10.6.0.0/16', '192.0.2.9', '192.0.2.9%ether1',
               bgp='true', distance='20', dynamic='true'),
            _r('10.5.0.0/30', '192.0.2.13%ether2', '192.0.2.13%ether2',
               ospf='true', distance='110', dynamic='true')],
        'ipv6/route': [
            _r('2001:db8:6::/48', '2001:db8::1%ether1',
               '2001:db8::1%ether1', bgp='true', distance='20')]})
    recs = {r['prefix']: r for r in run_service('routes', tmp_path)}
    assert recs['10.6.0.0/16']['protocol'] == 'bgp'
    assert recs['10.5.0.0/30']['protocol'] == 'ospf'
    assert recs['10.5.0.0/30']['nexthopIps'] == ['192.0.2.13']
    assert recs['2001:db8:6::/48']['protocol'] == 'bgp'
    assert recs['2001:db8:6::/48']['ipvers'] == 6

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


def _sess(name, addr, afi, **kw):
    """Shaped like a production routing/bgp/session row: one row per afi
    (local.afi), flags such as ebgp/ibgp present with an empty value"""
    rec = {'.id': '*2800001', 'name': name, 'established': 'true',
           'local.address': '192.0.2.2', 'local.afi': afi,
           'local.as': '64496', 'local.id': '192.0.2.2',
           'local.role': 'ebgp', 'remote.address': addr,
           'remote.afi': afi, 'remote.as': '64500',
           'remote.id': '192.0.2.1', 'hold-time': '3m',
           'keepalive-time': '1m', 'prefix-count': '5',
           'uptime': '6w4d4h58m21s140ms', 'ebgp': '',
           'remote.capabilities': 'mp,rr,as4', 'output.filter-chain': 'out'}
    rec.update(kw)
    return rec


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_bgp_established_sessions_per_afi(tmp_path):
    """v4 and v6 connections, each with its own session row"""
    rows = _run(tmp_path, [
        _conn('peer-v4', '192.0.2.1/32', vrf='main'),
        _conn('peer-v6', '2001:db8::1/128', afi='ipv6'),
    ], [
        _sess('peer-v4-1', '192.0.2.1', 'ip', **{'prefix-count': '0'}),
        _sess('peer-v6-1', '2001:db8::1', 'ipv6',
              **{'local.address': '2001:db8::2', 'prefix-count': '253276',
                 'remote.id': '192.0.2.1'}),
    ])
    assert set(rows) == {'192.0.2.1', '2001:db8::1'}
    v4, v6 = rows['192.0.2.1'], rows['2001:db8::1']
    assert (v4['afi'], v4['safi'], v4['state']) == \
        ('ipv4', 'unicast', 'Established')
    assert (v6['afi'], v6['safi'], v6['pfxRx']) == \
        ('ipv6', 'unicast', 253276)
    assert v4['pfxRx'] == 0
    assert v4['vrf'] == 'default'
    assert (v4['asn'], v4['peerAsn']) == (64496, 64500)
    assert v4['peerRouterId'] == '192.0.2.1' and v4['routerId'] == '192.0.2.2'
    assert (v4['holdTime'], v4['keepaliveTime']) == (180, 60)
    assert v6['updateSource'] == '2001:db8::2'
    # estdTime is the (millisecond) start time: uptime has an ms suffix
    assert v4['estdTime'] == 1_790_000_000_000 - (
        6 * 604800 + 4 * 86400 + 4 * 3600 + 58 * 60 + 21) * 1000


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_bgp_session_afi_wins_and_vrf(tmp_path):
    """A connection configured for ip,ipv6 whose session reports one afi
    yields a row for that afi only, carrying the right prefix count"""
    rows = _run(tmp_path, [
        _conn('a', '192.0.2.1/32', afi='ip,ipv6', vrf='red',
              **{'routing-table': 'red', 'nexthop-choice': 'force-self'}),
    ], [_sess('a-1', '192.0.2.1', 'ip', **{
        'prefix-count': '7', 'output.default-originate': 'always'})])
    [r] = rows.values()
    assert (r['afi'], r['pfxRx'], r['vrf']) == ('ipv4', 7, 'red')
    assert r['nhSelf'] is True and r['defOriginate'] is True


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_bgp_session_without_connection_name_join(tmp_path):
    """The session is found from the connection by address, not by name,
    and a connection with only a down session stays NotEstd"""
    rows = _run(tmp_path, [_conn('c', '192.0.2.5/32')],
                [_sess('other-1', '192.0.2.5', 'ip',
                       established='false')])
    assert rows['192.0.2.5']['state'] == 'NotEstd'

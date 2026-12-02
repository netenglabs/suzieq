"""Unit tests for path show towards a destination that is not polled: the
last polled hop must report the oif of its route, not a stale interface"""
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from suzieq.engines.pandas.path import PathObj

FIELDS = ['pathid', 'hopCount', 'namespace', 'hostname', 'iif', 'oif', 'vrf',
          'isL2', 'overlay', 'mtuMatch', 'inMtu', 'outMtu', 'protocol',
          'ipLookup', 'vtepLookup', 'macLookup', 'nexthopIp', 'hopError',
          'timestamp']

IF_COLS = ['namespace', 'hostname', 'ifname', 'mtu', 'type', 'ipAddressList',
           'ip6AddressList', 'state', 'vlan', 'master', 'macaddr',
           'timestamp', 'portmode']
RT_COLS = ['namespace', 'hostname', 'vrf', 'prefix', 'nexthopIps', 'oifs',
           'protocol', 'timestamp']
ARP_COLS = ['namespace', 'hostname', 'ipAddress', 'oif', 'macaddr', 'state',
            'remote']

R1_MAC = '00:00:5e:00:53:01'
R2_MAC = '00:00:5e:00:53:02'
ISP_MAC = '00:00:5e:00:53:99'


def _if(host, ifname, itype, ip4=None, ip6=None, mac=R1_MAC):
    return ['lab', host, ifname, 1500, itype, ip4 or [], ip6 or [], 'up', 0,
            '', mac, 0, 'routed']


def _rt(host, prefix, nhips, oifs, protocol='static'):
    return ['lab', host, 'default', prefix, np.array(nhips),
            np.array(oifs), protocol, 0]


def _arp(host, ip, oif, mac):
    return ['lab', host, ip, oif, mac, 'reachable', False]


# r1 (lo 10.0.0.1, 2001:db8::1) -- eth1/eth2 -- r2 -- wan0 -- unpolled ISP
IFS = [
    _if('r1', 'lo', 'loopback', ['10.0.0.1/32'], ['2001:db8::1/128']),
    _if('r1', 'eth1', 'ethernet', ['10.1.0.1/30'], ['2001:db8:1::1/64']),
    _if('r2', 'lo', 'loopback', ['10.0.0.2/32'], ['2001:db8::2/128'],
        R2_MAC),
    _if('r2', 'eth2', 'ethernet', ['10.1.0.2/30'], ['2001:db8:1::2/64'],
        R2_MAC),
    _if('r2', 'wan0', 'vlan', ['203.0.113.1/30'], ['2001:db8:ff::1/64'],
        R2_MAC),
]
ARPND = [
    _arp('r1', '10.1.0.2', 'eth1', R2_MAC),
    _arp('r1', '2001:db8:1::2', 'eth1', R2_MAC),
    _arp('r2', '10.1.0.1', 'eth2', R1_MAC),
    _arp('r2', '2001:db8:1::1', 'eth2', R1_MAC),
    _arp('r2', '203.0.113.2', 'wan0', ISP_MAC),
    _arp('r2', '2001:db8:ff::2', 'wan0', ISP_MAC),
]
# LPM results per looked up address
LPM = {
    '198.51.100.1': [_rt('r1', '0.0.0.0/0', ['10.1.0.2'], ['eth1']),
                     _rt('r2', '0.0.0.0/0', ['203.0.113.2'], ['wan0'])],
    '10.0.0.1': [_rt('r1', '10.0.0.1/32', [''], ['lo'], 'connected'),
                 _rt('r2', '10.0.0.1/32', ['10.1.0.1'], ['eth2'], 'ospf')],
    '10.0.0.2': [_rt('r1', '10.0.0.2/32', ['10.1.0.2'], ['eth1'], 'ospf'),
                 _rt('r2', '10.0.0.2/32', [''], ['lo'], 'connected')],
    '2001:db8:aaaa::1': [
        _rt('r1', '::/0', ['2001:db8:1::2'], ['eth1']),
        _rt('r2', '2001:db8:aaaa::/32', ['2001:db8:ff::2'], ['wan0'],
            'bgp')],
    '2001:db8::1': [
        _rt('r1', '2001:db8::1/128', [''], ['lo'], 'connected'),
        _rt('r2', '2001:db8::1/128', ['2001:db8:1::1'], ['eth2'], 'ospf')],
    '2001:db8::2': [
        _rt('r1', '2001:db8::2/128', ['2001:db8:1::2'], ['eth1'], 'ospf'),
        _rt('r2', '2001:db8::2/128', [''], ['lo'], 'connected')],
}


class _FakeSqObj:
    def __init__(self, table):
        self.table = table

    def get(self, **_kwargs):
        if self.table == 'interfaces':
            return pd.DataFrame(IFS, columns=IF_COLS)
        if self.table == 'arpnd':
            return pd.DataFrame(ARPND, columns=ARP_COLS)
        return pd.DataFrame()

    def lpm(self, **kwargs):
        addr = kwargs['address']
        addr = addr[0] if isinstance(addr, list) else addr
        df = pd.DataFrame(LPM.get(addr, []), columns=RT_COLS)
        for key in ['hostname', 'vrf']:
            if kwargs.get(key):
                df = df[df[key].isin(kwargs[key])]
        return df.reset_index(drop=True)


def _pathobj() -> PathObj:
    pobj = PathObj.__new__(PathObj)
    pobj.ctxt = MagicMock()
    pobj.iobj = MagicMock()
    pobj.iobj.schema.get_display_fields.return_value = list(FIELDS)
    pobj._get_table_sqobj = lambda table, **_: _FakeSqObj(table)
    return pobj


def _hops(df):
    return [(r.hostname, r.iif, r.oif) for r in df.itertuples()]


@pytest.mark.engines
@pytest.mark.path
@pytest.mark.parametrize('src, dest', [
    ('10.0.0.1', '198.51.100.1'),
    ('2001:db8::1', '2001:db8:aaaa::1'),
])
def test_path_unpolled_dest_oif(src, dest):
    """Each hop's oif is its route's oif, also on the last polled hop"""
    df = _pathobj().get(namespace=['lab'], src=src, dest=dest)
    assert _hops(df) == [('r1', 'lo', 'eth1'), ('r2', 'eth2', 'wan0')]


@pytest.mark.engines
@pytest.mark.path
@pytest.mark.parametrize('src, dest', [
    ('10.0.0.2', '198.51.100.1'),
    ('2001:db8::2', '2001:db8:aaaa::1'),
])
def test_path_unpolled_dest_oif_single_hop(src, dest):
    """Source is the last polled hop: oif is not the source interface"""
    df = _pathobj().get(namespace=['lab'], src=src, dest=dest)
    assert _hops(df) == [('r2', 'lo', 'wan0')]


@pytest.mark.engines
@pytest.mark.path
@pytest.mark.parametrize('src, dest', [
    ('10.0.0.1', '10.0.0.2'),
    ('2001:db8::2', '2001:db8::1'),
])
def test_path_polled_dest_oif_unchanged(src, dest):
    """Polled destination: oif of the last hop is the dest interface"""
    df = _pathobj().get(namespace=['lab'], src=src, dest=dest)
    if src == '10.0.0.1':
        assert _hops(df) == [('r1', 'lo', 'eth1'), ('r2', 'eth2', 'lo')]
    else:
        assert _hops(df) == [('r2', 'lo', 'eth2'), ('r1', 'eth1', 'lo')]

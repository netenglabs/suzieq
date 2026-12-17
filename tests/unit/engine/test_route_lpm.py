"""Unit tests for the routes engine longest prefix match"""
from unittest.mock import MagicMock

import pandas as pd
import pytest

from suzieq.engines.pandas.routes import RoutesObj

COLS = ['namespace', 'hostname', 'vrf', 'prefix', 'prefixlen', 'ipvers',
        'protocol', 'timestamp']


def _routesobj() -> RoutesObj:
    robj = RoutesObj.__new__(RoutesObj)
    robj.iobj = MagicMock()
    robj.iobj.schema.get_display_fields.side_effect = \
        lambda cols: list(COLS) if cols == ['default'] else list(cols)
    return robj


def _rt(host, prefix, vrf='default', protocol='static'):
    plen = int(prefix.split('/')[1])
    return ['lab', host, vrf, prefix, plen, 6 if ':' in prefix else 4,
            protocol, 0]


@pytest.mark.engines
@pytest.mark.parametrize('addr, routes, expected', [
    # Only a default route: it must be selected
    ('2001:db8:ffff::1',
     [_rt('r1', '::/0'), _rt('r1', '2001:db8:1::/48')],
     {('r1', 'default'): '::/0'}),
    # A more specific route wins over the default route
    ('2001:db8:1::1',
     [_rt('r1', '::/0'), _rt('r1', '2001:db8:1::/48'),
      _rt('r1', '2001:db8::/32')],
     {('r1', 'default'): '2001:db8:1::/48'}),
    # Selection is per host and VRF
    ('2001:db8:1::1',
     [_rt('r1', '::/0'), _rt('r2', '2001:db8::/32'),
      _rt('r2', '::/0', vrf='blue'), _rt('r3', '2001:db9::/32')],
     {('r1', 'default'): '::/0', ('r2', 'default'): '2001:db8::/32',
      ('r2', 'blue'): '::/0'}),
    # IPv4 behaves the same way
    ('192.0.2.1',
     [_rt('r1', '0.0.0.0/0'), _rt('r1', '198.51.100.0/24')],
     {('r1', 'default'): '0.0.0.0/0'}),
])
def test_lpm_selects_default_route(addr, routes, expected):
    """The default route is a valid longest prefix match for IPv4 and v6"""
    df = pd.DataFrame(routes, columns=COLS)
    rslt = _routesobj().lpm(address=addr, cached_df=df)
    got = {(r.hostname, r.vrf): r.prefix for r in rslt.itertuples()}
    assert got == expected

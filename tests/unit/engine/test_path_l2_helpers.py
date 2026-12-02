"""Unit tests for path engine L2 helpers: SVI/VRF lookup and FHR MAC
filtering with free-form (RouterOS-style) SVI and bridge names."""
from unittest.mock import MagicMock

import pandas as pd
import pytest

from suzieq.engines.pandas.path import PathObj

IF_COLS = ['namespace', 'hostname', 'ifname', 'type', 'vlan', 'master',
           'portmode', 'ipAddressList', 'ip6AddressList', 'state']


def _ifrow(host, ifname, itype, vlan=0, master='', portmode='routed',
           ips=None):
    return ['lab', host, ifname, itype, vlan, master, portmode,
            ips or [], [], 'up']


def _pathobj(if_rows, arpnd=None, macs=None):
    pobj = PathObj.__new__(PathObj)
    pobj._if_df = pd.DataFrame(if_rows, columns=IF_COLS)
    pobj._arpnd_df = arpnd if arpnd is not None else pd.DataFrame()
    pobj._macsobj = MagicMock()
    pobj._macsobj.get.return_value = (macs if macs is not None
                                      else pd.DataFrame())
    pobj._mlag_peers = {}
    return pobj


@pytest.mark.engines
@pytest.mark.path
@pytest.mark.parametrize('svi_name', ['br0v0010_AUTOMATION', 'vlan10',
                                      'Vlan10', 'irb.10'])
def test_get_vrf_svi_by_type_and_vlan(svi_name):
    """Access port in VLAN 10 maps to the VRF of the VLAN 10 SVI"""
    pobj = _pathobj([
        _ifrow('rtr1', 'ether2', 'ethernet', vlan=10, master='bridge',
               portmode='access'),
        _ifrow('rtr1', 'bridge-lan', 'bridge'),
        _ifrow('rtr1', svi_name, 'vlan', vlan=10, master='blue',
               ips=['10.10.0.1/24']),
        _ifrow('rtr1', 'br0v0020_OTHER', 'vlan', vlan=20, master='red'),
    ])
    assert pobj._get_vrf('rtr1', 'ether2', '') == 'blue'


@pytest.mark.engines
@pytest.mark.path
def test_get_vrf_name_match_wins():
    """Legacy vlanN name match is preferred over type/vlan candidates"""
    pobj = _pathobj([
        _ifrow('sw1', 'swp1', 'ethernet', vlan=10, master='bridge',
               portmode='access'),
        _ifrow('sw1', 'vlan10', 'vlan', vlan=10, master='blue'),
        _ifrow('sw1', 'otherv10', 'vlan', vlan=10, master='red'),
    ])
    assert pobj._get_vrf('sw1', 'swp1', '') == 'blue'


@pytest.mark.engines
@pytest.mark.path
def test_get_vrf_ignores_dotted_subif():
    """swp3.10 is a routed subinterface, not the VLAN 10 SVI"""
    pobj = _pathobj([
        _ifrow('sw1', 'swp1', 'ethernet', vlan=10, master='bridge',
               portmode='access'),
        _ifrow('sw1', 'swp3', 'ethernet'),
        _ifrow('sw1', 'swp3.10', 'vlan', vlan=10, master='red'),
        _ifrow('sw1', 'svi-ten', 'vlan', vlan=10, master='blue'),
    ])
    assert pobj._get_vrf('sw1', 'swp1', '') == 'blue'

    # Only a subinterface: no SVI, so default VRF
    pobj = _pathobj([
        _ifrow('sw1', 'swp1', 'ethernet', vlan=10, master='bridge',
               portmode='access'),
        _ifrow('sw1', 'swp3', 'ethernet'),
        _ifrow('sw1', 'swp3.10', 'vlan', vlan=10, master='red'),
    ])
    assert pobj._get_vrf('sw1', 'swp1', '') == ''


@pytest.mark.engines
@pytest.mark.path
def test_get_vrf_ambiguous_falls_back_to_default():
    """Two free-form vlan 10 interfaces in different VRFs: can't tell the
    SVI from a subinterface, keep the default VRF"""
    pobj = _pathobj([
        _ifrow('rtr1', 'ether2', 'ethernet', vlan=10, master='bridge',
               portmode='access'),
        _ifrow('rtr1', 'br0v0010', 'vlan', vlan=10, master='blue'),
        _ifrow('rtr1', 'wan-v10', 'vlan', vlan=10, master='red'),
        # a vlan interface that is itself a bridge port is never the SVI
        _ifrow('rtr1', 'trunk-v10', 'vlan', vlan=10, master='bridge'),
    ])
    assert pobj._get_vrf('rtr1', 'ether2', '') == ''


@pytest.mark.engines
@pytest.mark.path
def test_get_vrf_no_svi_and_trunk():
    """No SVI -> default; trunk ports aren't resolved via SVI"""
    rows = [
        _ifrow('rtr1', 'ether2', 'ethernet', vlan=10, master='bridge',
               portmode='access'),
        _ifrow('rtr1', 'ether3', 'ethernet', vlan=10, master='bridge',
               portmode='trunk'),
        _ifrow('rtr1', 'br0v0020', 'vlan', vlan=20, master='red'),
        _ifrow('rtr1', 'br0v0010', 'vlan', vlan=10, master='blue',
               portmode='routed'),
    ]
    pobj = _pathobj(rows[:1] + rows[2:3])
    assert pobj._get_vrf('rtr1', 'ether2', '') == ''
    pobj = _pathobj(rows)
    assert pobj._get_vrf('rtr1', 'ether3', '') == ''


@pytest.mark.engines
@pytest.mark.path
def test_find_fhr_skips_free_form_bridge_self_mac():
    """The bridge's own MAC entry (oif = bridge name, not 'bridge') must not
    be picked as the FHR port; the real port entry is used"""
    mac = '00:11:22:33:44:55'
    arpnd = pd.DataFrame([{
        'namespace': 'lab', 'hostname': 'rtr1', 'ipAddress': '10.10.0.1',
        'macaddr': mac, 'oif': 'br0v0010', 'remote': False, 'vrf': 'default',
    }])
    if_rows = [
        _ifrow('rtr1', 'br-lan', 'bridge'),
        _ifrow('rtr1', 'ether2', 'ethernet', vlan=1, master='bridge',
               portmode='access'),
        _ifrow('rtr1', 'br0v0010', 'vlan', vlan=10, master='',
               ips=['10.10.0.1/24']),
    ]
    macs = pd.DataFrame([
        {'namespace': 'lab', 'hostname': 'rtr1', 'macaddr': mac,
         'vlan': 10, 'oif': 'br-lan', 'flags': 'permanent'},
        {'namespace': 'lab', 'hostname': 'rtr1', 'macaddr': mac,
         'vlan': 10, 'oif': 'ether2', 'flags': 'permanent'},
    ])
    pobj = _pathobj(if_rows, arpnd=arpnd, macs=macs)
    fhr = pobj._find_fhr_df(None, '10.10.0.1')
    assert fhr.ifname.tolist() == ['ether2']
    assert fhr.vlan.tolist() == [10]

    # Only the bridge self entry: fall back to the SVI from the ARP oif
    pobj = _pathobj(if_rows, arpnd=arpnd, macs=macs.iloc[:1])
    fhr = pobj._find_fhr_df(None, '10.10.0.1')
    assert fhr.ifname.tolist() == ['br0v0010']

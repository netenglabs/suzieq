"""Unit tests for network find of ARP/ND learnt addresses: L3 bridge
interfaces (SVI or bridge with an IP) vs routed (sub)interfaces"""
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from suzieq.engines.pandas.network import NetworkObj

MAC = '00:00:5e:00:53:01'


class _FakeSqObj:
    """Minimal sqobject returning a fixed dataframe filtered on a few keys"""

    def __init__(self, df: pd.DataFrame):
        self.df = df

    def get(self, **kwargs):
        df = self.df
        for key in ['namespace', 'hostname', 'ifname', 'macaddr',
                    'ipAddress', 'master', 'type']:
            val = kwargs.get(key)
            if val and key in df.columns:
                df = df[df[key].isin(val)]
        return df.reset_index(drop=True)


def _netobj(ifs, arpnd, vlans, macs=None):
    # list columns are numpy arrays as read from parquet
    ifs = [x[:6] + [np.array(x[6], dtype=object)] + x[7:] for x in ifs]
    vlans = [x[:3] + [np.array(x[3], dtype=object)] for x in vlans]
    tables = {
        'interfaces': pd.DataFrame(ifs, columns=[
            'namespace', 'hostname', 'ifname', 'type', 'vlan', 'master',
            'ipAddressList', 'timestamp']),
        'arpnd': pd.DataFrame(arpnd, columns=[
            'namespace', 'hostname', 'ipAddress', 'oif', 'macaddr', 'remote',
            'timestamp']),
        'vlan': pd.DataFrame(vlans, columns=[
            'namespace', 'hostname', 'vlan', 'interfaces']),
        'macs': pd.DataFrame(macs or [], columns=[
            'namespace', 'hostname', 'vlan', 'macaddr', 'oif',
            'remoteVtepIp', 'flags', 'active', 'timestamp']),
    }
    nobj = NetworkObj.__new__(NetworkObj)
    nobj.iobj = MagicMock(end_time='', view='latest')
    nobj._get_table_sqobj = lambda table, **_: _FakeSqObj(tables[table])
    return nobj


def _find(nobj, addr):
    return nobj._find_addr_arp(addr)


@pytest.mark.engines
@pytest.mark.network
@pytest.mark.parametrize('addr', ['192.168.88.25', MAC])
def test_find_arp_on_bridge_interface(addr):
    """The IP is on the bridge interface itself (RouterOS, Linux)"""
    nobj = _netobj(
        ifs=[['lab', 'rtr1', 'bridge-lan', 'bridge', 0, '',
              ['192.168.88.1/24'], 0]],
        arpnd=[['lab', 'rtr1', '192.168.88.25', 'bridge-lan', MAC, False,
                0]],
        vlans=[['lab', 'rtr1', 1, ['bridge-lan', 'ether2']]])
    df = _find(nobj, addr)
    assert df[['hostname', 'ifname', 'type', 'l2miss']].values.tolist() == \
        [['rtr1', 'bridge-lan', 'bridged', True]]


@pytest.mark.engines
@pytest.mark.network
@pytest.mark.parametrize('members', [
    ['ether9', 'br-v10'],          # SVI on a vlan aware bridge
    ['ether9'],                    # SVI itself not listed as a member
])
def test_find_arp_on_svi(members):
    """A vlan interface whose VLAN is carried by other ports is an SVI"""
    nobj = _netobj(
        ifs=[['lab', 'rtr1', 'br-v10', 'vlan', 10, '', ['10.0.10.1/24'], 0]],
        arpnd=[['lab', 'rtr1', '10.0.10.5', 'br-v10', MAC, False, 0]],
        vlans=[['lab', 'rtr1', 10, members]])
    df = _find(nobj, '10.0.10.5')
    assert df[['hostname', 'ifname', 'type', 'vlan']].values.tolist() == \
        [['rtr1', 'br-v10', 'bridged', 10]]


@pytest.mark.engines
@pytest.mark.network
@pytest.mark.parametrize('vlans', [
    # the vlan table only lists the vlan interface itself (RouterOS)
    [['lab', 'rtr1', 101, ['to-core-v101']],
     ['lab', 'rtr1', 1, ['bridge', 'ether2']]],
    # the VLAN is not in the vlan table at all (Linux eth1.101)
    [['lab', 'rtr1', 1, ['bridge', 'ether2']]],
])
def test_find_arp_on_routed_subif(vlans):
    """A vlan interface no other port carries the VLAN of is a routed
    subinterface: not a bridged address (resolved via the address table)"""
    nobj = _netobj(
        ifs=[['lab', 'rtr1', 'to-core-v101', 'vlan', 101, '',
              ['10.10.10.2/30'], 0]],
        arpnd=[['lab', 'rtr1', '10.10.10.1', 'to-core-v101', MAC, False, 0]],
        vlans=vlans)
    assert _find(nobj, '10.10.10.1').empty


@pytest.mark.engines
@pytest.mark.network
def test_find_arp_on_vlan_if_without_vlan_data():
    """Without VLAN data for the host, a vlan interface is still treated as
    an SVI (previous behavior)"""
    nobj = _netobj(
        ifs=[['lab', 'rtr1', 'vlan10', 'vlan', 10, '', ['10.0.10.1/24'], 0]],
        arpnd=[['lab', 'rtr1', '10.0.10.5', 'vlan10', MAC, False, 0]],
        vlans=[['lab', 'other', 10, ['swp1']]])
    df = _find(nobj, '10.0.10.5')
    assert df[['hostname', 'ifname', 'type']].values.tolist() == \
        [['rtr1', 'vlan10', 'bridged']]


@pytest.mark.engines
@pytest.mark.network
def test_find_arp_on_physical_routed_if():
    """A routed physical port is never a bridged address"""
    nobj = _netobj(
        ifs=[['lab', 'rtr1', 'ether1', 'ethernet', 0, '', ['10.0.0.1/30'],
              0]],
        arpnd=[['lab', 'rtr1', '10.0.0.2', 'ether1', MAC, False, 0]],
        vlans=[])
    assert _find(nobj, '10.0.0.2').empty


@pytest.mark.engines
@pytest.mark.network
def test_bond_members_of_bridge_interface():
    """Bridge ports are not reported as bond members of an L3 bridge"""
    ifs = [['lab', 'rtr1', 'bridge-lan', 'bridge', 0, '', ['10.0.0.1/24'],
            0],
           ['lab', 'rtr1', 'ether2', 'ethernet', 1, 'bridge-lan', [], 0],
           ['lab', 'rtr1', 'bond0', 'bond', 0, '', ['10.1.0.1/30'], 0],
           ['lab', 'rtr1', 'ether3', 'bond_slave', 0, 'bond0', [], 0],
           ['lab', 'rtr1', 'ether4', 'bond_slave', 0, 'bond0', [], 0]]
    nobj = _netobj(ifs=ifs, arpnd=[], vlans=[])
    assert nobj._find_bond_members('lab', 'rtr1', 'bridge-lan', '') == \
        ['bridge-lan']
    assert nobj._find_bond_members('lab', 'rtr1', 'bond0', '') == \
        ['ether3', 'ether4']
    assert nobj._find_bond_members('lab', 'rtr1', 'ether2', '') == \
        ['ether2']

"""End-to-end checks that user input is never evaluated as code.

GHSA-jg82-c63p-pc59. The payloads only set an environment variable; if one
runs, the marker appears in os.environ and the test fails.
"""
import os

import pandas as pd
import pytest

from suzieq.shared.exceptions import UserQueryError
from suzieq.shared.utils import TrustedQuery
from suzieq.sqobjects import get_sqobject
from tests.conftest import create_dummy_config_file

MARKER = 'SQ_E2E_INJECTION_MARKER'
SET = f'@pd.io.common.os.environ.setdefault("{MARKER}", "ran")'
# Reaches os through the globals of the engine module, which has pd but
# not os, so this is the payload that would run on the old f-string query.
SET_SELF = ('@self.__class__.__init__.__globals__["pd"].io.common.os.'
            f'environ.setdefault("{MARKER}", "ran")')


@pytest.fixture(autouse=True)
def _marker():
    os.environ.pop(MARKER, None)
    yield
    assert MARKER not in os.environ, 'injected code was executed'


@pytest.fixture(scope='module')
def cfg():
    return create_dummy_config_file()


def _obj(cfg, table, **kwargs):
    return get_sqobject(table)(config_file=cfg, **kwargs)


@pytest.mark.parametrize('table', ['macs', 'interfaces', 'routes', 'device'])
@pytest.mark.parametrize('verb', ['get', 'unique', 'summarize'])
def test_query_str_rejected_for_every_verb(cfg, table, verb):
    kwargs = {'query_str': SET}
    if verb == 'unique':
        kwargs['columns'] = ['hostname']
    with pytest.raises(UserQueryError):
        getattr(_obj(cfg, table), verb)(**kwargs)


def test_add_filter_rejected(cfg):
    df = _obj(cfg, 'routes').get(add_filter=SET)
    assert 'error' in df.columns
    with pytest.raises(ValueError):
        _obj(cfg, 'routes').summarize(add_filter=SET)


@pytest.mark.parametrize('payload', [f'> 0 or {SET}', f'> 0 or {SET_SELF}',
                                     SET_SELF, f'1 and {SET_SELF}', '1; 2'])
def test_movecount_not_evaluated(cfg, payload):
    with pytest.raises(ValueError, match='invalid moveCount'):
        _obj(cfg, 'macs', view='all').get(moveCount=payload)


def test_movecount_still_filters(cfg):
    obj = _obj(cfg, 'macs', view='all')
    all_df = obj.get(moveCount='>= 0')
    assert 'error' not in all_df.columns and not all_df.empty
    assert 'error' not in obj.get(moveCount='3').columns
    assert obj.get(moveCount='> 100000').empty


def test_network_find_rejects_injected_address(cfg):
    """Rejected by the sqobject, before the engine is reached."""
    df = _obj(cfg, 'network').find(
        address=[f'1.1.1.1" or {SET} or "'])
    assert 'error' in df.columns


@pytest.fixture(scope='module')
def known_ip(cfg):
    """An address in the test data that network find resolves.

    The order of the ARP rows depends on the order the files are read in, and
    find returns nothing for some of the addresses, so pick the first one in
    sorted order that returns rows.
    """
    arp = _obj(cfg, 'arpnd').get(columns=['namespace', 'hostname',
                                          'ipAddress'])
    net = _obj(cfg, 'network')
    for addr in sorted(arp.ipAddress.unique()):
        try:
            if not net.find(address=[addr]).empty:
                return addr
        except ValueError:
            continue
    pytest.fail('no address in the test data resolves with network find')


def test_network_find_vlan_not_evaluated(cfg, known_ip):
    with pytest.raises(ValueError, match='invalid vlan'):
        _obj(cfg, 'network').find(address=[known_ip],
                                  vlan=f'1 or {SET}')


def test_network_find_vlan_list(cfg, known_ip):
    """A list of VLANs matches any of them, like a single VLAN does."""
    net = _obj(cfg, 'network')
    everything = net.find(address=[known_ip])
    assert not everything.empty
    vlans = sorted(everything.vlan.unique().tolist())[:2]
    one = [net.find(address=[known_ip], vlan=v) for v in vlans]
    both = net.find(address=[known_ip], vlan=vlans)
    assert len(both) == sum(len(x) for x in one) > 0
    assert set(both.vlan) == set(vlans)
    assert len(net.find(address=[known_ip], vlan=[])) == len(everything)


def test_network_find_vlan_list_not_evaluated(cfg, known_ip):
    with pytest.raises(ValueError, match='invalid vlan'):
        _obj(cfg, 'network').find(address=[known_ip],
                                  vlan=[10, f'1 or {SET}'])


def test_network_find_vrf_not_evaluated(cfg, known_ip):
    df = _obj(cfg, 'network').find(address=[known_ip],
                                   vrf=f'x" or {SET} or "')
    assert df.empty


@pytest.mark.parametrize('engine, expect_filter',
                         [('pandas', True), ('rest', False)])
def test_internal_filter_not_sent_by_rest_client(cfg, engine, expect_filter):
    """A REST client must not send add_filter: the server rejects it."""
    sent = {}

    def fake_get(**kwargs):
        sent.update(kwargs)
        return pd.DataFrame({'hostname': ['leaf01']})

    obj = _obj(cfg, 'routes', engine_name=engine)
    obj.engine.get = fake_get
    obj.get(hostname=['leaf01'], columns=['hostname'])
    assert ('add_filter' in sent) == expect_filter
    if expect_filter:
        assert isinstance(sent['add_filter'], TrustedQuery)


@pytest.mark.parametrize('kwargs, exc', [({'query_str': SET}, UserQueryError),
                                         ({'add_filter': SET}, ValueError)])
def test_lpm_rejects_unsafe_args(cfg, kwargs, exc):
    """The guard fires even when there is no data to filter."""
    with pytest.raises(exc):
        _obj(cfg, 'routes').lpm(address='10.0.0.1',
                                namespace=['no-such-ns'], **kwargs)

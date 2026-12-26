"""User input must never be evaluated as code by DataFrame.query().

Companion to GHSA-jg82-c63p-pc59. The payloads only set an environment
variable (harmless); if one executes, the marker shows up in os.environ.
"""
import ast
import os

import pandas as pd
import pytest

from suzieq.engines.pandas.engineobj import SqPandasEngine
from suzieq.engines.pandas.interfaces import InterfacesObj
from suzieq.engines.pandas.network import NetworkObj
from suzieq.shared.exceptions import UserQueryError
from suzieq.shared.schema import Schema, SchemaForTable
from suzieq.shared.utils import build_query_str, match_rows as _match
from suzieq.sqobjects.basicobj import SqObject

MARKER = 'SQ_QUERY_INJECTION_MARKER'
SET = f'@pd.io.common.os.environ.setdefault("{MARKER}", "ran")'


@pytest.fixture(autouse=True)
def _clean_marker():
    os.environ.pop(MARKER, None)
    yield
    assert MARKER not in os.environ, 'injected code was executed'
    os.environ.pop(MARKER, None)


@pytest.fixture(scope='module')
def schema():
    return SchemaForTable('vlan', Schema('suzieq/config/schema'))


def _engine(cls=SqPandasEngine):
    return cls.__new__(cls)


def test_build_query_str_backslash_cannot_break_quoting(schema):
    """Each hostname must stay one string literal, whatever it contains.

    A value ending in a backslash used to escape the closing quote, which
    let the next value's text escape the literal.
    """
    hosts = ['a\\', 'x" or ' + SET + ' or "']
    qstr = build_query_str([], schema, hostname=hosts)
    tree = ast.parse(qstr, mode='eval')  # a broken literal fails here
    consts = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)]
    assert consts == hosts
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


@pytest.mark.parametrize('val', [f'1 or {SET}', '1; import os', '1)('])
def test_build_query_str_rejects_non_numeric(schema, val):
    with pytest.raises(ValueError):
        build_query_str([], schema, vlan=val)
    with pytest.raises(ValueError):
        build_query_str([], schema, vlan='!' + val)


def test_build_query_str_numeric_still_works(schema):
    assert build_query_str([], schema, vlan='>= 10') == '(vlan >= 10)'
    assert 'vlan != 5' in build_query_str([], schema, vlan='!5')


@pytest.mark.parametrize('addr', [
    f'1.1.1.1" or {SET} or "', f'1:1::" or {SET} or "', 'zz:zz', ''])
def test_network_address_validation(addr):
    with pytest.raises(ValueError):
        NetworkObj._validate_address(addr)


def test_network_address_validation_accepts_valid():
    for addr in ['10.0.0.1', '2001:db8::1', '00:11:22:aa:bb:cc']:
        assert NetworkObj._validate_address(addr) == addr


def test_subnet_filter_rejects_bad_prefix():
    eng = _engine()
    addrs = pd.Series(['10.0.0.1'])
    with pytest.raises(ValueError):
        eng._in_any_subnet(addrs, [f'10.0.0.0/8" or {SET} or "'])
    mask = eng._in_any_subnet(addrs, ['10.0.0.0/8'])
    assert mask.tolist() == [True]


def test_path_match_treats_values_as_data():
    df = pd.DataFrame({'hostname': ['leaf01'], 'vrf': ['default']})
    assert _match(df, hostname='leaf01', vrf='default').shape[0] == 1
    assert _match(df, hostname=f'x" or {SET} or "').empty


def test_vlan_filter_rejects_non_integers():
    eng = _engine(InterfacesObj)
    df = pd.DataFrame({'vlan': [1], 'vlanList': [[1]]})
    with pytest.raises(ValueError):
        eng._check_vlan_match([f'1 or {SET}'], df)


def test_describe_query_str_disabled():
    obj = SqObject.__new__(SqObject)
    obj._table = 'vlan'
    with pytest.raises(UserQueryError):
        obj.describe(query_str=SET)

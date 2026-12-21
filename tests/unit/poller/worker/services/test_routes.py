import io
import os
import tempfile
from shutil import rmtree

import pytest
import textfsm

from suzieq.db.parquet.parquetdb import SqParquetDB
from suzieq.poller.worker.services.routes import RoutesService
from suzieq.shared.schema import Schema, SchemaForTable
from suzieq.shared.utils import load_sq_config
from tests.conftest import create_dummy_config_file

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '../../../../../suzieq/config/textfsm_templates'
                        '/linux_routes.tfsm')
V6_NEXTHOP_DATA = os.path.join(HERE, 'data/linux_ipv4_route_v6_nexthop.txt')


@pytest.fixture
def routes_service():
    """Provide a RoutesService instance backed by a temp config"""
    data_dir = tempfile.mkdtemp()
    cfg_file = create_dummy_config_file(datadir=data_dir)
    cfg = load_sq_config(config_file=cfg_file)
    schema = Schema(cfg['schema-directory'])
    schema_tab = SchemaForTable('routes', schema)
    db_access = SqParquetDB(cfg, None)
    keys = ['namespace', 'hostname', 'vrf', 'prefix']
    service = RoutesService('routes', {}, 15, 'state', keys, [], schema_tab,
                            None, db_access, 'forever')
    yield service
    os.remove(cfg_file)
    rmtree(data_dir)


def _parse_linux_routes(path):
    with open(TEMPLATE, encoding='utf-8') as tmpl, \
            open(path, encoding='utf-8') as data:
        fsm = textfsm.TextFSM(tmpl)
        rows = fsm.ParseText(data.read())
        return [dict(zip(fsm.header, row)) for row in rows]


@pytest.mark.poller
@pytest.mark.poller_worker
@pytest.mark.poller_unit_tests
def test_linux_ipv4_route_with_ipv6_nexthops(routes_service):
    """IPv4 routes using 'via inet6' (RFC 5549) nexthops are kept as IPv4"""
    cleaned = routes_service._clean_linux_data(
        _parse_linux_routes(V6_NEXTHOP_DATA), [])
    routes = {r['prefix']: r for r in cleaned}

    assert 'viaFamily' not in cleaned[0]
    assert set(routes) == {'10.0.0.1/32', '10.0.0.3/32', '10.0.0.6/32',
                           '10.1.0.0/31', '172.16.1.0/24', '0.0.0.0/0',
                           '::0/0', '2001:db8::/64'}

    ecmp = routes['10.0.0.1/32']
    assert ecmp['ipvers'] == 4
    assert ecmp['nexthopIps'] == ['fe80::5054:ff:fe0d:3be',
                                  'fe80::5054:ff:fe1a:473d']
    assert ecmp['oifs'] == ['swp2', 'swp1']
    assert ecmp['weights'] == ['1', '1']
    assert ecmp['protocol'] == 'bgp'

    assert routes['10.0.0.3/32']['nexthopIps'] == [
        'fe80::5054:ff:fe1a:473d']
    assert routes['10.0.0.3/32']['oifs'] == ['swp1']
    assert routes['10.0.0.6/32']['nexthopIps'] == ['172.16.1.6']
    assert routes['10.1.0.0/31']['ipvers'] == 4

    # An IPv4 default route with an IPv6 nexthop must stay IPv4
    assert routes['0.0.0.0/0']['ipvers'] == 4
    assert routes['0.0.0.0/0']['nexthopIps'] == ['fe80::5054:ff:fe1a:473d']

    # A real IPv6 route is unaffected
    assert routes['2001:db8::/64']['ipvers'] == 6


@pytest.mark.poller
@pytest.mark.poller_worker
@pytest.mark.poller_unit_tests
def test_linux_dual_stack_default_routes_survive_merge(routes_service):
    """BGP unnumbered: IPv4 and IPv6 default routes both print as 'default'.

    process_data() merges entries keyed on vrf+prefix before cleaning, so the
    two defaults must not be collapsed into one record.
    """
    with open(TEMPLATE, encoding='utf-8') as tmpl:
        routes_service.defn = {'cumulus': {'textfsm': textfsm.TextFSM(tmpl)}}
    with open(V6_NEXTHOP_DATA, encoding='utf-8') as data:
        raw = [{'namespace': 'ns', 'hostname': 'leaf01',
                'devtype': 'cumulus', 'status': 0, 'data': data.read(),
                'timestamp': 0}]

    routes = {r['prefix']: r for r in routes_service.process_data(raw)}

    assert '0.0.0.0/0' in routes
    assert '::0/0' in routes
    assert routes['0.0.0.0/0']['ipvers'] == 4
    assert routes['::0/0']['ipvers'] == 6
    for dflt in ('0.0.0.0/0', '::0/0'):
        assert routes[dflt]['nexthopIps'] == ['fe80::5054:ff:fe1a:473d']
        assert not any(k.endswith('-_2nd') for k in routes[dflt])

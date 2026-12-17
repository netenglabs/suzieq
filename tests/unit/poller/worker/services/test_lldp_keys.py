"""LLDP rows are keyed per neighbor, not per local port

A port can have several neighbors (shared segments, point-to-multipoint
links). Each must be stored, shown and deleted on its own.
"""
import os
import tempfile
from pathlib import Path
from shutil import rmtree

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from suzieq.db.parquet.parquetdb import SqParquetDB
from suzieq.poller.worker.services.service import Service
from suzieq.shared.schema import Schema, SchemaForTable
from suzieq.shared.utils import load_sq_config
from tests.conftest import create_dummy_config_file

# pylint: disable=redefined-outer-name

NBR_KEYS = ['ifname', 'peerHostname', 'peerIfname', 'peerMacaddr',
            'peerIfindex']


def _nbr(ifname: str, peer: str, peer_if: str, mac='00:00:00:00:00:00',
         ts: int = 1000) -> dict:
    return {'namespace': 'ns1', 'hostname': 'leaf01', 'ifname': ifname,
            'peerHostname': peer, 'peerIfname': peer_if,
            'peerMacaddr': mac, 'peerIfindex': 0,
            'subtype': ('mac address' if peer_if == '-'
                        else 'interface name'),
            'description': '', 'mgmtIP': '', 'deviceSession': 0,
            'timestamp': ts, 'active': True}


@pytest.fixture
def lldp_env():
    """Config, schema and parquet DB in a scratch data directory"""
    data_dir = tempfile.mkdtemp()
    cfg_file = create_dummy_config_file(datadir=data_dir)
    cfg = load_sq_config(config_file=cfg_file)
    schema = SchemaForTable('lldp', Schema(cfg['schema-directory']))
    yield cfg, schema, data_dir
    os.remove(cfg_file)
    rmtree(data_dir)


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_lldp_keys_schema_and_service(lldp_env):
    """The schema and the service definition key on the neighbor"""
    cfg, schema, _ = lldp_env
    assert schema.key_fields() == ['namespace', 'hostname'] + NBR_KEYS
    svc_file = Path(cfg['service-directory']) / 'lldp.yml'
    svc = yaml.safe_load(svc_file.read_text())
    assert svc['keys'] == NBR_KEYS


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_lldp_diff_vanished_neighbor_on_busy_port(lldp_env):
    """A neighbor leaving a port that keeps other neighbors is deleted"""
    cfg, schema, _ = lldp_env
    service = Service('lldp', None, 15, 'state',
                      ['namespace', 'hostname'] + NBR_KEYS, [], schema,
                      None, SqParquetDB(cfg, None), 'forever')
    old = [_nbr('swp1', 'spine01', 'swp1'),
           _nbr('swp1', 'peer01', 'eth7'),
           _nbr('swp1', 'peer02', '-', mac='02:00:00:00:00:07')]
    new = [_nbr('swp1', 'spine01', 'swp1'),
           _nbr('swp1', 'peer02', '-', mac='02:00:00:00:00:07')]
    adds, dels = service.get_diff(old, new, add_all=False)
    assert not adds
    assert dels == [old[1]]

    # two ports of one peer on a shared segment, told apart by MAC only
    new2 = new + [_nbr('swp1', 'peer02', '-', mac='02:00:00:00:00:08')]
    adds, dels = service.get_diff(new, new2, add_all=False)
    assert adds == [new2[2]]
    assert not dels


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_lldp_latest_view_keeps_all_neighbors(lldp_env):
    """The latest view keeps one row per neighbor, honouring deletes"""
    cfg, schema, data_dir = lldp_env
    rows = [_nbr('swp1', 'spine01', 'swp1'),
            _nbr('swp1', 'peer01', 'eth7'),
            _nbr('swp1', 'peer02', '-', mac='02:00:00:00:00:07'),
            _nbr('swp2', 'spine02', 'swp1')]
    gone = dict(_nbr('swp1', 'peer01', 'eth7', ts=2000), active=False)
    df = pd.DataFrame(rows + [gone])
    folder = Path(data_dir) / 'lldp' / f'sqvers={schema.version}' / \
        'namespace=ns1' / 'hostname=leaf01'
    folder.mkdir(parents=True)
    pq.write_table(pa.Table.from_pandas(
        df.drop(columns=['namespace', 'hostname']), preserve_index=False),
        folder / 'data.parquet')

    fields = schema.fields
    out = SqParquetDB(cfg, None).read(
        'lldp', 'pandas', start_time='', end_time='', columns=fields,
        view='latest', key_fields=schema.key_fields(), namespace=[]) \
        .query('active')
    got = sorted(zip(out.ifname, out.peerHostname))
    assert got == [('swp1', 'peer02'), ('swp1', 'spine01'),
                   ('swp2', 'spine02')]

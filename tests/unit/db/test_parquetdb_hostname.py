"""parquetdb.read filters on hostname as a dataset filter, not a query."""
import pytest

from suzieq.db import get_sqdb_engine
from suzieq.db.parquet.parquetdb import SqParquetDB
from suzieq.shared.schema import Schema, SchemaForTable
from suzieq.shared.utils import load_sq_config
from tests.conftest import create_dummy_config_file

TABLE = 'routes'


@pytest.fixture(scope='module')
def pqdb():
    cfg = load_sq_config(config_file=create_dummy_config_file())
    return get_sqdb_engine(cfg, TABLE, None, None), cfg


def _read(pqdb, **kwargs):
    db, cfg = pqdb
    sch = SchemaForTable(TABLE, Schema(cfg['schema-directory']))
    return db.read(TABLE, 'pandas', start_time='', end_time='',
                   columns=sch.fields, view='latest',
                   key_fields=sch.key_fields(), **kwargs)


def test_hostname_is_a_dataset_filter(pqdb, monkeypatch):
    seen = []
    orig = SqParquetDB.build_ds_filters

    def spy(self, start, end, schema, **kwargs):
        seen.append(dict(kwargs))
        return orig(self, start, end, schema, **kwargs)

    monkeypatch.setattr(SqParquetDB, 'build_ds_filters', spy)
    everything = _read(pqdb, namespace=['dual-bgp'])
    host = everything.hostname.iloc[0]
    assert everything.hostname.nunique() > 1

    seen.clear()
    df = _read(pqdb, namespace=['dual-bgp'], hostname=[host])
    assert seen and all(k.get('hostname') == [host] for k in seen)
    assert set(df.hostname) == {host}
    assert len(df) == (everything.hostname == host).sum()


def test_hostname_is_matched_exactly(pqdb):
    host = _read(pqdb, namespace=['dual-bgp']).hostname.iloc[0]
    assert _read(pqdb, namespace=['dual-bgp'], hostname=[host[:-1]]).empty

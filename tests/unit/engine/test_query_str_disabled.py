"""query_str must never reach DataFrame.query (GHSA-jg82-c63p-pc59)."""
import pandas as pd
import pytest

from suzieq.engines.pandas.engineobj import SqPandasEngine
from suzieq.shared.exceptions import UserQueryError


def _engine():
    # Bypass __init__; _handle_user_query_str uses no instance state.
    return SqPandasEngine.__new__(SqPandasEngine)


def test_query_str_payload_not_executed(tmp_path):
    marker = tmp_path / 'pwned'
    payload = f'@pd.io.common.os.system("touch {marker}")'
    df = pd.DataFrame({'hostname': ['leaf01']})
    with pytest.raises(UserQueryError):
        _engine()._handle_user_query_str(df, payload)
    assert not marker.exists(), 'injected command was executed'


def test_plain_query_str_rejected():
    df = pd.DataFrame({'hostname': ['leaf01']})
    with pytest.raises(UserQueryError):
        _engine()._handle_user_query_str(df, 'hostname == "leaf01"')


def test_empty_query_str_passthrough():
    df = pd.DataFrame({'hostname': ['leaf01']})
    assert _engine()._handle_user_query_str(df, '') is df
    assert _engine()._handle_user_query_str(df, None) is df


def test_trusted_query_is_applied():
    from suzieq.shared.utils import TrustedQuery
    df = pd.DataFrame({'a': [1, 2]})
    out = _engine()._handle_user_query_str(df, TrustedQuery('a > 1'))
    assert out.a.tolist() == [2]


def test_trusted_query_failure_keeps_cause():
    """An internal filter failing is chained to its real cause."""
    from suzieq.shared.utils import TrustedQuery
    df = pd.DataFrame({'a': [1, 2]})
    with pytest.raises(UserQueryError) as exc:
        _engine()._handle_user_query_str(df, TrustedQuery('missing > 1'))
    assert exc.value.__cause__ is not None
    assert 'missing' in str(exc.value.__cause__)

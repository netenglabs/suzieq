import pytest

from suzieq.poller.worker.services.svcparser import \
    cons_recs_from_json_template


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_template_tolerates_non_dict_entries():
    """A non-dict value among dict entries (e.g. a RouterOS singleton
    returned where a list was expected) yields defaults, not a crash"""
    data = {'a': 'bare-string', 'b': {'name': 'n1', 'value': '5'}}

    recs = cons_recs_from_json_template(
        '*/["name: name", "value: val?|x"]', data)

    assert recs == [{'name': None, 'val': 'x'}, {'name': 'n1', 'val': '5'}]

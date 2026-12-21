"""YAML errors in inventory files must not echo the file content, which may
contain device credentials.
"""
import re

import pytest

from suzieq.poller.controller.source.ansible import AnsibleSourceModel
from suzieq.poller.controller.utils.inventory_utils import read_inventory
from suzieq.shared.exceptions import InventorySourceError

BAD_YAML = [
    'all:\n  password: "s3cr3t-pw\n',          # unterminated quote
    'all:\n  password: s3cr3t: pw\n',          # mapping values not allowed
    'all: [s3cr3t-pw\n',                       # unclosed flow sequence
]


@pytest.mark.parametrize('content', BAD_YAML)
def test_native_inventory_yaml_error_does_not_leak(content, tmp_path):
    """read_inventory must report the location, not the offending line"""
    inv_file = tmp_path / 'inventory.yml'
    inv_file.write_text(content)

    with pytest.raises(InventorySourceError) as exc:
        read_inventory(str(inv_file))

    msg = str(exc.value)
    assert 's3cr3t' not in msg
    assert re.search(r'\(line \d+, column \d+\)', msg), msg
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__


@pytest.mark.parametrize('content', BAD_YAML)
def test_ansible_inventory_yaml_error_does_not_leak(content, tmp_path):
    """The Ansible source model must report the location, not the line"""
    inv_file = tmp_path / 'hosts.yml'
    inv_file.write_text(content)

    with pytest.raises(ValueError) as exc:
        AnsibleSourceModel(path=str(inv_file))

    assert 's3cr3t' not in str(exc.value)
    assert re.search(r'\(line \d+, column \d+\)', str(exc.value))

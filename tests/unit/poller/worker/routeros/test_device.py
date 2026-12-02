import json

import pytest

from suzieq.shared.utils import parse_routeros_duration
from tests.unit.poller.worker.routeros.harness import run_service

TS_MS = 1_790_000_000_000


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
@pytest.mark.parametrize('dur,secs', [
    ('9w3m53s', 9 * 604800 + 3 * 60 + 53),
    ('7s', 7),
    ('1d2h3m4s500ms', 93784.5),
    ('01:02:03', 3723),
    ('0s', 0),
])
def test_parse_routeros_duration(dur, secs):
    assert parse_routeros_duration(dur) == pytest.approx(secs)


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
@pytest.mark.parametrize('bad', ['', '9w junk', 'never', '5x'])
def test_parse_routeros_duration_rejects_garbage(bad):
    with pytest.raises(ValueError):
        parse_routeros_duration(bad)


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_device_normalization(tmp_path):
    (tmp_path / 'system_identity.json').write_text(
        json.dumps({'name': 'rtr-a'}))
    (tmp_path / 'system_resource.json').write_text(json.dumps({
        'architecture-name': 'arm64', 'board-name': 'CCR2004-1G-12S+2XS',
        'total-memory': '4294967296', 'uptime': '1d0h0m10s',
        'version': '7.21beta2 (testing)'}))
    (tmp_path / 'system_routerboard.json').write_text(json.dumps({
        'model': 'CCR2004-1G-12S+2XS', 'routerboard': 'true',
        'serial-number': 'TESTSERIAL1'}))

    [rec] = run_service('device', tmp_path, TS_MS)

    assert rec['hostname'] == 'rtr-a'
    assert rec['model'] == 'CCR2004-1G-12S+2XS'
    assert rec['version'] == '7.21beta2'
    assert rec['vendor'] == 'MikroTik'
    assert rec['os'] == 'routeros'
    assert rec['architecture'] == 'arm64'
    assert rec['memory'] == 4096
    assert rec['serialNumber'] == 'TESTSERIAL1'
    assert rec['status'] == 'alive'
    assert rec['bootupTimestamp'] == TS_MS / 1000 - 86410


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_device_chr_without_serial(tmp_path):
    """CHR (x86 VM) reports routerboard=false and no serial-number"""
    (tmp_path / 'system_identity.json').write_text(
        json.dumps({'name': 'chr-1'}))
    (tmp_path / 'system_resource.json').write_text(json.dumps({
        'architecture-name': 'x86_64', 'board-name': 'CHR',
        'total-memory': '1073741824', 'uptime': '5m', 'version':
        '7.20 (stable)'}))
    (tmp_path / 'system_routerboard.json').write_text(
        json.dumps({'routerboard': 'false'}))

    [rec] = run_service('device', tmp_path, TS_MS)
    assert rec['model'] == 'CHR'
    assert rec['serialNumber'] == ''


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_device_chr_without_routerboard_menu(tmp_path):
    """Production CHR: system/routerboard is missing, so the node gives []"""
    (tmp_path / 'system_identity.json').write_text(
        json.dumps({'name': 'chr-2'}))
    (tmp_path / 'system_resource.json').write_text(json.dumps({
        'architecture-name': 'x86_64',
        'board-name': 'CHR QEMU Standard PC (i440FX + PIIX, 1996)',
        'total-memory': '8589934592', 'uptime': '6w4d4h58m38s',
        'version': '7.19.6 (stable)'}))
    (tmp_path / 'system_routerboard.json').write_text('[]')

    [rec] = run_service('device', tmp_path, TS_MS)
    assert rec['model'].startswith('CHR QEMU')
    assert rec['serialNumber'] == '' and rec['memory'] == 8192
    assert rec['version'] == '7.19.6'
    assert rec['bootupTimestamp'] == TS_MS / 1000 - (
        6 * 604800 + 4 * 86400 + 4 * 3600 + 58 * 60 + 38)

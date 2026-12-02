import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write

TS_MS = 1_790_000_000_000


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_time_synchronized(tmp_path):
    write(tmp_path, {
        'system/ntp/client': {
            'enabled': 'true', 'mode': 'unicast', 'status': 'synchronized',
            'servers': 'ntp.example.net,ntp2.example.net',
            'synced-server': 'ntp.example.net', 'synced-stratum': '2',
            'system-offset': '-1.5', 'vrf': 'main'},
        'system/clock': {'time-zone-name': 'Etc/UTC'}})
    [rec] = run_service('time', tmp_path, TS_MS)
    assert rec['ntpEnabled'] == 'yes'
    assert rec['ntpSync'] == 'yes'
    assert rec['ntpServer'] == 'ntp.example.net'
    assert rec['stratum'] == 2
    assert rec['offset'] == '-1.5 msec'
    assert rec['timezone'] == 'Etc/UTC'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_time_stopped(tmp_path):
    write(tmp_path, {
        'system/ntp/client': {
            'enabled': 'false', 'status': 'stopped', 'servers': '',
            'vrf': 'main'},
        'system/clock': {'time-zone-name': 'manual'}})
    [rec] = run_service('time', tmp_path, TS_MS)
    assert rec['ntpEnabled'] == 'no'
    assert rec['ntpSync'] == 'no'
    assert rec['ntpServer'] == ''
    assert rec['stratum'] == 0
    assert rec['offset'] == ''
    assert rec['timezone'] == 'manual'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_time_enabled_not_yet_synced(tmp_path):
    write(tmp_path, {
        'system/ntp/client': {
            'enabled': 'true', 'status': 'started',
            'servers': 'ntp.example.net'},
        'system/clock': {'time-zone-name': 'Etc/UTC'}})
    [rec] = run_service('time', tmp_path, TS_MS)
    assert rec['ntpEnabled'] == 'yes'
    assert rec['ntpSync'] == 'no'
    assert rec['ntpServer'] == 'ntp.example.net'

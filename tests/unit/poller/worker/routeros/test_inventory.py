import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write

TS_MS = 1_790_000_000_000


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_inventory_switch(tmp_path):
    write(tmp_path, {
        'system/routerboard': {
            'routerboard': 'true', 'model': 'CRS000-TEST',
            'serial-number': 'TESTSER0001', 'current-firmware': '7.15.2',
            'revision': 'r2'},
        'system/resource': {'board-name': 'CRS000-TEST',
                            'version': '7.20 (stable)'},
        'system/health': [
            {'.id': '*1', 'name': 'cpu-temperature', 'type': 'C',
             'value': '50'},
            {'.id': '*2', 'name': 'fan-state', 'type': '', 'value': 'ok'},
            {'.id': '*3', 'name': 'fan1-speed', 'type': 'RPM',
             'value': '1200'},
            {'.id': '*4', 'name': 'fan2-speed', 'type': 'RPM', 'value': '0'},
            {'.id': '*5', 'name': 'psu1-voltage', 'type': 'V',
             'value': '24.0'},
            {'.id': '*6', 'name': 'psu2-voltage', 'type': 'V', 'value': '0'},
            {'.id': '*7', 'name': 'psu1-current', 'type': 'A',
             'value': '0.1'},
        ]})
    recs = {r['name']: r for r in run_service('inventory', tmp_path, TS_MS)}
    assert set(recs) == {'chassis', 'fan-1', 'fan-2', 'power-1', 'power-2'}
    chassis = recs['chassis']
    assert (chassis['type'], chassis['model'], chassis['serial'],
            chassis['version'], chassis['vendor'], chassis['status']) == (
        'chassis', 'CRS000-TEST', 'TESTSER0001', '7.15.2', 'MikroTik',
        'present')
    assert recs['fan-1']['status'] == 'present'
    assert recs['fan-2']['status'] == 'failed'
    assert recs['fan-2']['type'] == 'fan'
    assert recs['power-1']['status'] == 'present'
    assert recs['power-2']['status'] == 'absent'
    assert recs['power-2']['type'] == 'power'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_inventory_board_voltage_is_not_a_psu(tmp_path):
    """A plain 'voltage' sensor (board input voltage, e.g. RB3011) is no
    power supply: only psuN-* sensors create power entries"""
    write(tmp_path, {
        'system/routerboard': {
            'routerboard': 'true', 'model': 'RB000', 'serial-number': 'S1',
            'current-firmware': '7.20'},
        'system/resource': {'board-name': 'RB000', 'version': '7.20 (stable)'},
        'system/health': [
            {'name': 'voltage', 'type': 'V', 'value': '23.7'},
            {'name': 'temperature', 'type': 'C', 'value': '29'}]})
    recs = run_service('inventory', tmp_path, TS_MS)
    assert sorted(r['name'] for r in recs) == ['chassis']


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_inventory_chr(tmp_path):
    """CHR: no serial, no health data; model comes from board-name"""
    write(tmp_path, {
        'system/routerboard': {'routerboard': 'false'},
        'system/resource': {'board-name': 'CHR', 'version': '7.20 (stable)'},
        'system/health': []})
    [rec] = run_service('inventory', tmp_path, TS_MS)
    assert rec['name'] == 'chassis'
    assert rec['model'] == 'CHR'
    assert rec['serial'] == ''


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_inventory_chr_real_shape(tmp_path):
    """Production CHR: system/routerboard does not exist (the node returns
    []) and system/health answers one dict, not a list of sensors"""
    write(tmp_path, {
        'system/routerboard': [],
        'system/resource': {
            'board-name': 'CHR QEMU Standard PC (i440FX + PIIX, 1996)',
            'version': '7.19.6 (stable)'},
        'system/health': {'state': 'disabled',
                          'state-after-reboot': 'enabled'}})
    [rec] = run_service('inventory', tmp_path, TS_MS)
    assert rec['name'] == 'chassis' and rec['type'] == 'chassis'
    assert rec['model'].startswith('CHR QEMU')
    assert rec['serial'] == '' and rec['vendor'] == 'MikroTik'


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_inventory_sfp_modules(tmp_path):
    write(tmp_path, {
        'system/routerboard': {'routerboard': 'true', 'model': 'CRS000-TEST',
                               'serial-number': 'TESTSER0001'},
        'system/resource': {'board-name': 'CRS000-TEST',
                            'version': '7.20 (stable)'},
        'system/health': [],
        'interface/ethernet/monitor': [
            {'name': 'ether1', 'status': 'link-ok', 'rate': '1Gbps'},
            {'name': 'sfp-sfpplus1', 'status': 'link-ok', 'rate': '10Gbps',
             'sfp-module-present': 'true', 'sfp-vendor-name': 'ACME',
             'sfp-vendor-part-number': 'TEST-SFP-10G',
             'sfp-vendor-serial': 'TESTXCVR0001',
             'sfp-vendor-revision': 'A', 'sfp-type': 'SFP/SFP+/SFP28',
             'eeprom': '00 11 22'},
            {'name': 'sfp-sfpplus2', 'status': 'no-link',
             'sfp-module-present': 'false'},
        ]})
    recs = {r['name']: r for r in run_service('inventory', tmp_path, TS_MS)}
    assert set(recs) == {'chassis', 'sfp-sfpplus1', 'sfp-sfpplus2'}
    xcvr = recs['sfp-sfpplus1']
    assert (xcvr['type'], xcvr['status'], xcvr['vendor'], xcvr['model'],
            xcvr['partNum'], xcvr['partType'], xcvr['serial'],
            xcvr['version']) == (
        'xcvr', 'present', 'ACME', 'TEST-SFP-10G', 'TEST-SFP-10G',
        'SFP/SFP+/SFP28', 'TESTXCVR0001', 'A')
    empty = recs['sfp-sfpplus2']
    assert (empty['type'], empty['status'], empty['serial']) == (
        'xcvr', 'absent', '')

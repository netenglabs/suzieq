import pytest

from tests.unit.poller.worker.routeros.harness import run_service
from tests.unit.poller.worker.routeros.utils import write

IFACES = [
    {'name': 'bridge', 'mac-address': '78:9A:18:00:00:01', 'running': 'true'},
    {'name': 'sfp-sfpplus1', 'mac-address': '78:9A:18:00:00:02',
     'running': 'true'},
]
BONDS = [
    {'name': 'bond1', 'mlag-id': '10', 'running': 'true',
     'disabled': 'false'},
    {'name': 'bond2', 'mlag-id': '20', 'running': 'false',
     'disabled': 'false'},
    {'name': 'bond-local', 'running': 'true', 'disabled': 'false'},
]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_mlag_legacy_singleton(tmp_path):
    write(tmp_path, {
        'interface/bridge/mlag': {'bridge': 'bridge',
                                  'peer-port': 'sfp-sfpplus1'},
        'interface/bonding': BONDS,
        'interface': IFACES,
    }, version='7.15.2 (stable)')
    recs = run_service('mlag', tmp_path)
    assert len(recs) == 1
    r = recs[0]
    assert (r['systemId'], r['peerLink'], r['peerLinkStatus']) == \
        ('78:9A:18:00:00:01', 'sfp-sfpplus1', 'up')
    assert r['state'] == 'active' and r['role'] == ''
    assert (r['mlagDualPortsList'], r['mlagDualPortsCnt']) == (['bond1'], 1)
    assert (r['mlagErrorPortsList'], r['mlagErrorPortsCnt']) == \
        (['bond2'], 1)
    assert r['mlagSinglePortsCnt'] == 0
    assert not [k for k in r if k.startswith('_')]


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_mlag_disabled_emits_nothing(tmp_path):
    # Real answer of a CRS328 (7.15.2) with MLAG not configured
    write(tmp_path, {
        'interface/bridge/mlag': {'.about': 'disabled', 'bridge': 'none',
                                  'peer-port': 'none'},
        'interface/bonding': [],
        'interface': IFACES,
    }, version='7.15.2 (stable)')
    assert run_service('mlag', tmp_path) == []


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_mlag_per_bridge_with_monitor_fields(tmp_path):
    write(tmp_path, {
        'interface/bridge': [
            {'name': 'bridge-other'},
            {'name': 'bridge', 'mlag-peer-port': 'sfp-sfpplus1',
             'mlag-state': 'connected', 'mlag-active-role': 'primary'}],
        'interface/bonding': BONDS[:1],
        'interface': IFACES,
    }, version='7.22.1 (stable)')
    recs = run_service('mlag', tmp_path)
    assert len(recs) == 1
    assert (recs[0]['state'], recs[0]['role']) == ('active', 'primary')
    assert recs[0]['mlagDualPortsList'] == ['bond1']


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_mlag_peer_port_down_is_dead(tmp_path):
    ifaces = [dict(x, running='false') if x['name'] == 'sfp-sfpplus1' else x
              for x in IFACES]
    write(tmp_path, {
        'interface/bridge': [{'name': 'bridge',
                              'mlag-peer-port': 'sfp-sfpplus1'}],
        'interface/bonding': [],
        'interface': ifaces,
    }, version='7.22 (stable)')
    r = run_service('mlag', tmp_path)[0]
    assert (r['state'], r['peerLinkStatus']) == ('dead', 'down')


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_mlag_per_bridge_unconfigured(tmp_path):
    write(tmp_path, {
        'interface/bridge': [{'name': 'bridge'}],
        'interface/bonding': [], 'interface': IFACES,
    }, version='7.22 (stable)')
    assert run_service('mlag', tmp_path) == []


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_first_commands_unique_across_services():
    """sq-poller -i (FileNode) replays saved outputs keyed by the first
    command of each service entry: two services sharing it would swallow
    each other's data (e.g. mlag 7.22+ and vlan both on interface/bridge)"""
    import yaml
    from tests.unit.poller.worker.routeros.harness import CONFIG_DIR, DEVTYPE

    owner = {}
    for path in sorted(CONFIG_DIR.glob('*.yml')):
        svc = yaml.safe_load(path.read_text())
        defns = (svc or {}).get('apply', {}).get(DEVTYPE)
        if not defns:
            continue
        for defn in defns if isinstance(defns, list) else [defns]:
            cmd = defn['command']
            first = cmd[0]['command'] if isinstance(cmd, list) else cmd
            assert owner.setdefault(first, path.stem) == path.stem, \
                f'{path.stem} and {owner[first]} both start with {first}'

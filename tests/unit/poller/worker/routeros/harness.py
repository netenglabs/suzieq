"""Run a SuzieQ service's RouterOS normalization over REST fixture files.

Fixtures live in a directory per device, one file per REST menu path with
'/' replaced by '_' (ip/route -> ip_route.json). Query strings such as
?.proplist= are ignored when locating the file. A 'monitor:<menu>'
command reads '<menu>/monitor' (interface_ethernet_monitor.json) and is
empty when that fixture is absent.
"""
import json
from pathlib import Path
from typing import Dict, List

import yaml

from suzieq.poller.worker.services.service import Service
from suzieq.poller.worker.services.service_manager import ServiceManager
from suzieq.shared.schema import Schema, SchemaForTable

CONFIG_DIR = Path(__file__).parents[5] / 'suzieq' / 'config'
DEVTYPE = 'routeros'


def _cmds(defn) -> List[str]:
    cmd = defn['command']
    return [c['command'] for c in cmd] if isinstance(cmd, list) else [cmd]


def load_service(name: str) -> Service:
    svc_def = yaml.safe_load((CONFIG_DIR / f'{name}.yml').read_text())
    if DEVTYPE not in svc_def['apply']:
        raise KeyError(f'{name}.yml has no {DEVTYPE} section')
    schemas = Schema(str(CONFIG_DIR / 'schema'))
    cls = Service.get_plugins().get(svc_def['service'], Service)
    return cls(svc_def['service'], svc_def['apply'],
               svc_def.get('period', 60), svc_def.get('type', 'state'),
               svc_def.get('keys', []), svc_def.get('ignore-fields', []),
               SchemaForTable(svc_def['service'], schema=schemas),
               None, None, 'test')


def raw_outputs(svc: Service, fixture_dir: Path, hostname: str,
                version: str, timestamp_ms: int) -> List[Dict]:
    out = []
    defn = svc._get_def_for_version(  # pylint: disable=protected-access
        svc.defn[DEVTYPE], version)
    for cmd in _cmds(defn):
        path = cmd.split('?', 1)[0]
        monitor = path.startswith('monitor:')
        if monitor:
            path = path[len('monitor:'):] + '/monitor'
        fname = fixture_dir / (path.replace('/', '_') + '.json')
        data = ('[]' if monitor and not fname.exists()
                else fname.read_text())
        out.append({
            'status': 200, 'timestamp': timestamp_ms,
            'cmd_timestamp': timestamp_ms, 'cmd': cmd, 'devtype': DEVTYPE,
            'namespace': 'test', 'hostname': hostname,
            'address': fixture_dir.name, 'version': version,
            'data': data,
        })
    return out


def run_service(name: str, fixture_dir: Path,
                timestamp_ms: int = 1_790_000_000_000) -> List[Dict]:
    fixture_dir = Path(fixture_dir)
    ident = json.loads((fixture_dir / 'system_identity.json').read_text())
    res = json.loads((fixture_dir / 'system_resource.json').read_text())
    version = res['version'].split()[0]
    svc = load_service(name)
    # Mirror ServiceManager: compile textfsm etc. for the routeros entry
    defns = svc.defn[DEVTYPE]
    for defn in defns if isinstance(defns, list) else [defns]:
        ServiceManager._parse_nos_version(  # pylint: disable=protected-access
            svc, str(CONFIG_DIR / f'{name}.yml'), {}, DEVTYPE, defn)
    raw = raw_outputs(svc, fixture_dir, ident['name'], version, timestamp_ms)
    return svc.process_data(raw)

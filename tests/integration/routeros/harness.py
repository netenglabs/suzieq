"""Run a SuzieQ service's RouterOS normalization over captured REST output.

Captures live in a directory per device, one file per REST menu path with
'/' replaced by '_' (ip/route -> ip_route.json). Query strings such as
?.proplist= are ignored when locating the capture.

    python tests/integration/routeros/harness.py <service> <capture_dir>...
"""
import json
import sys
from pathlib import Path
from typing import Dict, List

import yaml

from suzieq.poller.worker.services.service import Service
from suzieq.poller.worker.services.service_manager import ServiceManager
from suzieq.shared.schema import Schema, SchemaForTable

CONFIG_DIR = Path(__file__).parents[3] / 'suzieq' / 'config'
DEVTYPE = 'routeros'


def _cmds(defn) -> List[str]:
    if isinstance(defn, list):
        raise ValueError('versioned routeros definitions not handled yet')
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


def raw_outputs(svc: Service, capture_dir: Path, hostname: str,
                version: str, timestamp_ms: int) -> List[Dict]:
    out = []
    for cmd in _cmds(svc.defn[DEVTYPE]):
        path = cmd.split('?', 1)[0]
        fname = capture_dir / (path.replace('/', '_') + '.json')
        out.append({
            'status': 200, 'timestamp': timestamp_ms,
            'cmd_timestamp': timestamp_ms, 'cmd': cmd, 'devtype': DEVTYPE,
            'namespace': 'test', 'hostname': hostname,
            'address': capture_dir.name, 'version': version,
            'data': fname.read_text(),
        })
    return out


def run_service(name: str, capture_dir: Path,
                timestamp_ms: int = 1_790_000_000_000) -> List[Dict]:
    capture_dir = Path(capture_dir)
    ident = json.loads((capture_dir / 'system_identity.json').read_text())
    res = json.loads((capture_dir / 'system_resource.json').read_text())
    version = res['version'].split()[0]
    svc = load_service(name)
    # Mirror ServiceManager: compile textfsm etc. for the routeros entry
    ServiceManager._parse_nos_version(  # pylint: disable=protected-access
        svc, str(CONFIG_DIR / f'{name}.yml'), {}, DEVTYPE,
        svc.defn[DEVTYPE])
    raw = raw_outputs(svc, capture_dir, ident['name'], version, timestamp_ms)
    return svc.process_data(raw)


if __name__ == '__main__':
    for d in sys.argv[2:]:
        recs = run_service(sys.argv[1], Path(d))
        print(f'## {d}: {len(recs)} records')
        print(json.dumps(recs, indent=1, default=str))

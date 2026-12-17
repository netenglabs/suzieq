"""devconfig for RouterOS: timestamp stripping and secret redaction"""
import pytest

from suzieq.poller.worker.services.devconfig import ConfigService
from suzieq.poller.worker.services.service_manager import ServiceManager
from tests.unit.poller.worker.routeros.harness import CONFIG_DIR, load_service

SECRETS = ['s3cr3tVALUE', 'Zm9vYmFyYmF6cXV4']

# one case per key style: (line template with {s}, key name)
CASES = [
    '/user add name=a password={s} group=full',
    '/user add name=a password="{s} with space" group=full',
    '/user add name=a PASSWORD={s}',
    '/interface wireguard add name=wg0 private-key="{s}="',
    '/interface wireguard peers add preshared-key="{s}=" public-key="pub="',
    '/ip ipsec identity add peer=p secret={s}',
    '/ip ipsec identity add peer=p secret="{s}\\"quoted"',
    '/routing ospf interface-template add auth-key={s}',
    '/routing rip interface-template add authentication-key={s}',
    '/snmp community add authentication-password={s} '
    'encryption-password={s}',
    '/interface wireless security-profiles add wpa-pre-shared-key={s} '
    'wpa2-pre-shared-key={s}',
    '/interface wifi security add name=s passphrase="{s}"',
    '/routing bgp connection add name=c tcp-md5-key={s}',
    '/radius add address=192.0.2.1 secret={s}',
    '/interface l2tp-client add name=l ipsec-secret={s} password={s}',
]
# RouterOS non-terse style: value wrapped across a continuation line
WRAPPED = ('/interface wireguard\nadd name=wg0 listen-port=1 \\\n'
           '    private-key="{s}\\\n    tail=" mtu=1420\n')


def _clean(text):
    svc = load_service('devconfig')
    ServiceManager._parse_nos_version(  # pylint: disable=protected-access
        svc, str(CONFIG_DIR / 'devconfig.yml'), {}, 'routeros',
        svc.defn['routeros'])
    raw = [{'devtype': 'routeros', 'hostname': 'r1', 'namespace': 'test',
            'status': 0, 'timestamp': 1_790_000_000_000,
            'cmd_timestamp': 1_790_000_000_000, 'cmd': '/export terse',
            'address': '192.0.2.1', 'version': '7.20', 'data': text}]
    return svc.process_data(raw)


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_yaml_entry():
    svc = load_service('devconfig')
    assert svc.defn['routeros']['command'] == '/export terse'
    assert isinstance(svc, ConfigService)


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
@pytest.mark.parametrize('line', CASES)
def test_secret_values_redacted(line):
    for secret in SECRETS:
        out = _clean('# 2026-01-01 00:00:00 by RouterOS 7.20\n'
                     + line.format(s=secret) + '\n')
        cfg = out[0]['config']
        assert secret not in cfg
        assert '<redacted>' in cfg
        assert cfg.startswith(line.split()[0])  # rest of line kept


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_wrapped_quoted_value_redacted():
    cfg = _clean(WRAPPED.format(s='s3cr3tVALUE'))[0]['config']
    assert 's3cr3tVALUE' not in cfg and 'tail=' not in cfg
    assert 'private-key=<redacted> mtu=1420' in cfg


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_secret_inside_quoted_script_redacted():
    line = ('/system scheduler add name=s on-event="/tool fetch '
            'url=\\"http://192.0.2.1/\\" user=u password=\\"s3cr3tVALUE\\" '
            'x=1; /user add name=b password=s3cr3tVALUE" interval=1d')
    cfg = _clean(line)[0]['config']
    assert 's3cr3tVALUE' not in cfg
    assert cfg.count('password=<redacted>') == 2
    assert cfg.endswith('" interval=1d') and 'name=s on-event=' in cfg


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_non_secrets_untouched():
    line = ('/user settings set always-allow-password-login=yes\n'
            '/interface wireguard peers add public-key="pub=" '
            'allowed-address=192.0.2.0/24 comment="has spaces"')
    assert _clean(line)[0]['config'] == line


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_timestamp_stripped_and_stable():
    body = '# software id = AAAA-BBBB\n/system identity set name=r1\n'
    a = _clean('# 2026-01-01 00:00:00 by RouterOS 7.20\r\n'
               + body.replace('\n', '\r\n'))
    b = _clean('# 2027-05-05 10:10:10 by RouterOS 7.20\n' + body)
    assert a == b
    assert a[0]['config'] == body.strip('\n')
    assert a[0]['config'].startswith('# software id')


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
def test_ansi_removed_and_empty():
    out = _clean('\x1b[32m/system identity set name=r1\x1b[0m\n')
    assert out[0]['config'] == '/system identity set name=r1'
    assert _clean('') == []

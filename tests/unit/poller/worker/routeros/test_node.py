"""RouterosNode against a local aiohttp server speaking the /rest dialect"""
import base64
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from suzieq.poller.worker.inventory.inventory import CommandPacer
from suzieq.poller.worker.nodes.node import Node, RouterosNode

USER, PASS = 'ro', 'secret'
DATA = {
    'system/resource': {'board-name': 'RB5009UG+S+', 'uptime': '2d3h',
                        'version': '7.20 (stable)'},
    'system/identity': {'name': 'edge-1'},
    'ip/route': [{'.id': '*1', 'dst-address': '0.0.0.0/0'}],
    'interface/ethernet': [
        {'.id': '*1', 'disabled': 'false', 'name': 'ether1'},
        {'.id': '*2', 'disabled': 'true', 'name': 'ether2'},
        {'.id': '*3', 'disabled': 'false', 'name': 'sfp1'}],
    'interface/wifi': [{'.id': '*7', 'disabled': 'true', 'name': 'wifi1'}],
}


def _app(seen: list) -> web.Application:
    expected = 'Basic ' + base64.b64encode(f'{USER}:{PASS}'.encode()).decode()

    async def rest(request: web.Request) -> web.Response:
        seen.append(str(request.rel_url))
        if request.headers.get('Authorization') != expected:
            return web.json_response({'error': 401, 'message': 'Unauthorized'},
                                     status=401)
        path = request.match_info['path']
        if path in ('interface/bridge/mlag', 'ip/route/broken'):
            return web.json_response(
                {'error': 500, 'message': 'Internal Server Error'},
                status=500)
        if path == 'ip/route/bad':
            return web.json_response(
                {'error': 400, 'message': 'Bad Request',
                 'detail': 'unknown parameter bad'}, status=400)
        if path not in DATA:
            return web.json_response(
                {'error': 400, 'message': 'Bad Request',
                 'detail': 'no such command or directory'}, status=400)
        return web.json_response(DATA[path])

    async def monitor(request: web.Request) -> web.Response:
        body = await request.json()
        seen.append((str(request.rel_url), body))
        if request.match_info['path'] == 'interface/bridge':
            return web.json_response(
                {'error': 400, 'message': 'Bad Request',
                 'detail': 'no such command'}, status=400)
        ids = body['numbers'].split(',')
        return web.json_response(
            [{'name': f'if{i}', 'status': 'link-ok'} for i in ids])

    app = web.Application()
    app.router.add_get('/rest/{path:.+}', rest)
    app.router.add_post('/rest/{path:.+}/monitor', monitor)
    return app


async def _node(port: int, password: str = PASS) -> Node:
    return await Node().initialize(
        address='127.0.0.1', port=port, transport='http',
        devtype='routeros', username=USER, password=password,
        cmd_pacer=CommandPacer(0), namespace='lab')


@pytest.fixture
async def server():
    seen = []
    srv = TestServer(_app(seen))
    await srv.start_server()
    srv.seen = seen
    yield srv
    await srv.close()


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_init_reads_identity_version_uptime(server):
    node = await _node(server.port)
    try:
        assert isinstance(node, RouterosNode)
        assert node.hostname == 'edge-1'
        assert node.version == '7.20'
        assert node.bootupTimestamp > 0
    finally:
        await node._close_connection()


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_gather_passes_query_and_reports_errors(server):
    node = await _node(server.port)
    out = []

    async def cb(res, _):
        out.extend(res)
    try:
        await node._exec_cmd(cb, ['ip/route?.proplist=dst-address',
                                  'system/routerboard', 'ip/route/bad'],
                             None)
    finally:
        await node._close_connection()

    assert '/rest/ip/route?.proplist=dst-address' in server.seen
    ok, missing, bad = out
    assert ok['status'] == 200
    assert json.loads(ok['data']) == DATA['ip/route']
    assert ok['devtype'] == 'routeros' and ok['hostname'] == 'edge-1'
    # A menu absent on this model (e.g. routerboard on CHR) is no data
    assert missing['status'] == 200
    assert json.loads(missing['data']) == []
    # Any other 400 is still an error
    assert bad['status'] == 400
    assert 'unknown parameter' in bad['data']['error']


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_bad_credentials_do_not_initialize(server):
    node = await _node(server.port, password='wrong')
    try:
        assert node.hostname == '127.0.0.1'
        assert node.version != '7.20'
        assert not node.is_connected
    finally:
        await node._close_connection()


# ---- CLI (SSH) dispatch -------------------------------------------------
@pytest.fixture
async def ssh_server():
    import asyncssh

    class Srv(asyncssh.SSHServer):
        def password_auth_supported(self):
            return True

        def validate_password(self, username, password):
            return (username, password) == (USER, PASS)

    async def handle(process):
        cmd = process.command
        if cmd == '/export terse':
            process.stdout.write('# 2026-01-01 00:00:00 by RouterOS 7.20\r\n'
                                 '/system identity set name=edge-1\r\n')
            process.exit(0)
        else:
            process.stderr.write('bad command name\n')
            process.exit(1)

    srv = await asyncssh.listen(
        '127.0.0.1', 0, server_factory=Srv, process_factory=handle,
        server_host_keys=[asyncssh.generate_private_key('ssh-ed25519')])
    srv.port = srv.sockets[0].getsockname()[1]
    yield srv
    srv.close()
    await srv.wait_closed()


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_cli_cmd_goes_over_ssh_not_rest(server, ssh_server):
    node = await _node(server.port)
    node.SSH_PORT = ssh_server.port
    node.ignore_known_hosts = True
    out = []

    async def cb(res, _):
        out.extend(res)
    try:
        seen_before = len(server.seen)
        await node._exec_cmd(cb, ['/export terse', 'system/identity',
                                  '/bogus'], None)
    finally:
        await node._close_connection()

    # only the REST command reached the REST server
    assert server.seen[seen_before:] == ['/rest/system/identity']
    cli, rest, bad = out  # order of cmd_list is preserved
    assert cli['cmd'] == '/export terse' and cli['status'] == 0
    assert 'name=edge-1' in cli['data'] and cli['cmd_timestamp']
    assert cli['hostname'] == 'edge-1' and cli['devtype'] == 'routeros'
    assert rest['status'] == 200
    assert bad['status'] == 1 and 'bad command' in bad['data']['error']


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_cli_connection_failure_is_error_result(server):
    node = await _node(server.port)
    node.SSH_PORT = 1  # nothing listens
    node.ignore_known_hosts = True
    out = []

    async def cb(res, _):
        out.extend(res)
    try:
        await node._exec_cmd(cb, ['/export terse'], None)
    finally:
        await node._close_connection()
    assert out[0]['cmd'] == '/export terse'
    assert out[0]['status'] != 0 and 'error' in out[0]['data']


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_500_is_empty_only_for_listed_menus(server):
    node = await _node(server.port)
    out = []

    async def cb(res, _):
        out.extend(res)
    try:
        await node._exec_cmd(cb, ['interface/bridge/mlag', 'ip/route/broken'],
                             None)
    finally:
        await node._close_connection()

    mlag, broken = out
    assert mlag['status'] == 200 and json.loads(mlag['data']) == []
    assert broken['status'] == 500


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_monitor_cmd_lists_enabled_entries_then_posts(server):
    node = await _node(server.port)
    out = []

    async def cb(res, _):
        out.extend(res)
    try:
        seen_before = len(server.seen)
        await node._exec_cmd(cb, ['monitor:interface/ethernet',
                                  'monitor:interface/wifi',
                                  'monitor:interface/nonexistent'], None)
    finally:
        await node._close_connection()

    assert server.seen[seen_before:] == [
        '/rest/interface/ethernet?.proplist=.id,disabled',
        ('/rest/interface/ethernet/monitor', {'numbers': '*1,*3',
                                              'once': ''}),
        '/rest/interface/wifi?.proplist=.id,disabled',
        '/rest/interface/nonexistent?.proplist=.id,disabled',
    ]
    eth, wifi, missing = out
    assert eth['cmd'] == 'monitor:interface/ethernet'
    assert eth['status'] == 200
    assert json.loads(eth['data']) == [
        {'name': 'if*1', 'status': 'link-ok'},
        {'name': 'if*3', 'status': 'link-ok'}]
    # only disabled entries: no monitor call, no data
    assert wifi['status'] == 200 and json.loads(wifi['data']) == []
    # missing menu is treated like any missing menu
    assert missing['status'] == 200 and json.loads(missing['data']) == []


@pytest.mark.poller
@pytest.mark.poller_unit_tests
@pytest.mark.poller_worker
async def test_monitor_cmd_failure_is_error_result(server):
    DATA['interface/bridge'] = [{'.id': '*9', 'name': 'bridge'}]
    node = await _node(server.port)
    out = []

    async def cb(res, _):
        out.extend(res)
    try:
        await node._exec_cmd(cb, ['monitor:interface/bridge'], None)
    finally:
        await node._close_connection()
        del DATA['interface/bridge']
    assert out[0]['cmd'] == 'monitor:interface/bridge'
    assert out[0]['status'] == 400
    assert 'no such command' in out[0]['data']['error']

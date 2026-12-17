from typing import Awaitable, TypeVar, Dict, Callable, List, Optional
from abc import abstractmethod
from collections import defaultdict
import time
from datetime import datetime, timezone
import logging
import random
from http import HTTPStatus
import json
import re
import operator
from urllib.parse import urlparse
import asyncio
from asyncio.subprocess import PIPE, DEVNULL
# pylint: disable=redefined-builtin
from concurrent.futures._base import TimeoutError

from packaging import version as version_parse
import xmltodict
import asyncssh
import aiohttp

from suzieq.poller.worker.services.service import RsltToken
from suzieq.shared.utils import get_timestamp_from_junos_time, \
    known_devtypes, parse_relative_timestamp, parse_routeros_duration, \
    routeros_bool
from suzieq.shared.exceptions import (PollingError, SqPollerConfError,
                                      UnknownDevtypeError)

logger = logging.getLogger(__name__)

IOS_TIME_AFTER_DISCOVERY = 60   # time to wait after ios(xe,xr) auto-discovery

TNode = TypeVar('TNode', bound='Node')


# pylint: disable=broad-except, attribute-defined-outside-init
class Node:
    '''Class defining communicating with a device for telemetry

    The device class provides most of the basic functionality necessary to
    communicate with a device. In this base class, we don't know the device
    type i.e. whether the device is a device running EOS, IOSXE etc. Once this
    info is known, the class of the device switches from this base class to
    the device-specific class such as EosNode, IosXENode etc. Every such
    device-specific class has its own specific function for fetching the data
    that'll help determine what commands to issue to a device given its
    version, type etc.

    A device type is either determined automatically (if we use SSH transport)
    or is specified by the user (mandatory for any other transport).

    A device is using this base class then only when it doesn't know its
    device type. So, till the device type is known, we keep invoking the
    method _detect_node_type, backing off every so often. If the device is
    an unsupported device, we do mark it as "unknown" to avoid re-initing
    the info constantly.

    To reduce the overhead of setting up an SSH connection everytime we want
    to communicate, we use persistent SSH sessions to the extent possible. In
    some cases, creating this persistent session is not so easy. This is true
    for IOS devices, and so the device-specific class for those cases handle
    this in their own way. Any transport but SSH does not support persistence.

    Its possible when a device comes back up after a reboot, the device's info
    has changed such as its version. We'll need to re-init this data in order
    to continue fetching data from a device correctly in such a case. This is
    easy to do in case of SSH as the persistent connection is torn down when
    the device reboots. We don't have a good way to handle this with any other
    transport because they don;t have a persistent connection.

    The caller of this class MUST follow the following flow:
        * Create the class
        * Call initialize with the kwargs of at least the IP address of device,
          username, password (or keyfile)
        * Call run to start the node's polling
        * Call post_commands to request node to execute commands on device &
          return data. You'll need to supply a callback fn to call after the
          data is available.
    '''
    SLEEP_BET_CMDS_SLOW = 5  # seconds slow hosts wait between commands

    CONN_INITIAL_BACKOFF = 1  # (s) initial backoff time after conn failure
    CONN_INITIAL_BACKOFF_SLOW = 30  # same as before but for slow hosts
    CONNECTION_ATTEMPTS = 4  # How many connection attempts each time
    MIN_WAIT_TIME_CONN_FAIL = 60  # (s) wait time when all conn attempts failed
    MIN_WAIT_TIME_DATA_INIT_FAIL = 50  # (s) wait time dev data init failed
    # same as before but for slow hosts
    MIN_WAIT_TIME_DATA_INIT_FAIL_SLOW = 120

    # pylint: disable=too-many-statements
    async def initialize(self, **kwargs) -> TNode:
        '''Since the class is largely async, we need a diff init'''

        if not kwargs:
            raise ValueError

        self.devtype = None  # Device type
        self.pvtkey_file = ""     # SSH private keyfile
        self.prev_result = {}  # No updates if nothing changed
        self.nsname = None
        self.svc_cmd_mapping = defaultdict(lambda: {})  # Not used yet
        self.logger = logging.getLogger(__name__)
        self.port = 0
        self.backoff = 15  # secs to backoff
        self.init_again_at = 0  # after this epoch secs, try init again
        self._connect_again_at = 0  # after this epoch secs, try connection
        self.connect_timeout = kwargs.get('connect_timeout', 15)
        # _is_connecting tells if the poller is connecting, this prevents the
        # commands to proceed if the node data are not yet initialized
        self._is_connecting = False
        self.cmd_timeout = 10  # default command timeout in seconds
        self.bootupTimestamp = 0
        self.version = "all"   # OS Version to pick the right defn
        self._service_queue = None
        self._conn = None
        self._tunnel = None
        self.svcs_proc = set()
        self.error_svcs_proc = set()
        self._conn_lock = asyncio.Lock()
        self._last_exception = None
        self._exception_timestamp = None
        self._current_exception: Optional[Exception] = None
        self.api_key = None
        self._fetching_dev_data = False  # If we are fetching the dev data
        self._stdin = self._stdout = self._long_proc = None
        self._max_retries_on_auth_fail = (kwargs.get('retries_on_auth_fail')
                                          or 0) + 1
        self._retry = self._max_retries_on_auth_fail
        self._discovery_lock = asyncio.Lock()
        self._cmd_pacer = kwargs.get('cmd_pacer')
        self.per_cmd_auth = kwargs.get('per_cmd_auth', True)

        self.address = kwargs["address"]
        self.hostname = kwargs["address"]  # default till we get hostname
        self.username = kwargs.get("username", "vagrant") or "vagrant"
        self.password = kwargs.get("password", "vagrant") or "vagrant"
        self.transport = kwargs.get("transport", "ssh")
        self.nsname = kwargs.get("namespace", "default")
        self.port = kwargs.get("port", 0)
        self.devtype = None
        self.ssh_config_file = kwargs.get("ssh_config_file", None)
        self.enable_password = kwargs.get('enable_password')

        passphrase: str = kwargs.get("passphrase", None)
        jump_host = kwargs.get("jump_host", "")
        if jump_host:
            jump_result = urlparse(jump_host)
            self.jump_user = jump_result.username or self.username
            self.jump_host = jump_result.hostname
            self.jump_host_key = None
            if jump_result.port:
                self.jump_port = jump_result.port
            else:
                self.jump_port = 22
            pvtkey_file = kwargs.pop('jump_host_key_file')
            if pvtkey_file:
                self.jump_host_key = self._decrypt_pvtkey(pvtkey_file,
                                                          passphrase)
                if not self.jump_host_key:
                    raise SqPollerConfError('Unable to read private key file'
                                            f' at {pvtkey_file}')
        else:
            self.jump_host = None
            self.jump_host_key = None

        self.ignore_known_hosts = kwargs.get('ignore_known_hosts', False)
        self.slow_host = kwargs.get('slow_host', False)
        # Number of commands to issue in parallel
        if self._cmd_pacer.max_cmds:
            # Limit the num of parallel cmds we can issue when we have limits
            self.batch_size = 1
        else:
            # 4 is a number we picked to limit using up too many SSH sessions
            # Many newer implementations allow upto 5 simultaneous SSH sessions
            self.batch_size = 4
        pvtkey_file = kwargs.get("ssh_keyfile", None)
        if pvtkey_file:
            self.pvtkey = self._decrypt_pvtkey(pvtkey_file, passphrase)
            if not self.pvtkey:
                self.logger.error("ERROR: Falling back to password for "
                                  f"{self.address}:{self.port}")
                self.pvtkey = None
        else:
            self.pvtkey = None

        self._init_service_queue()

        devtype = kwargs.get("devtype", None)
        if devtype:
            self._set_devtype(devtype, '')
            self.logger.warning(
                f'{devtype} supplied for {self.address}:{self.port}')

        if self.transport == "ssh":
            self.port = self.port or 22
            # If a devtype is provided do not perform the initial connection
            # we want to do the connection once. So that we don't need to
            # open and close it in the case of 'iosxe', 'ios', 'iosxr'.
            if not self.devtype:
                await self._init_ssh(init_dev_data=False)
        elif self.transport in ("http", "https"):
            self.port = self.port or (443 if self.transport == "https" else 80)
            if self.devtype:
                # Checking devtype to ensure we didn't get a REST transport
                # without also providing the device type.
                await self._init_rest()

        if not devtype:
            if self.transport != 'ssh':
                self.logger.error(
                    'devtype MUST be specified in inventory file if transport'
                    f'is not ssh for {self.address}')
                return self
            elif self.is_connected:
                # So we have a connection, lets figure out if we know what
                # to do with this device
                await self._detect_node_type()

        # Now we know the dev type, fetch the data we need about the
        # device to get cracking
        if not self.devtype and self._retry:
            # Unable to connect to the node, schedule later another attempt
            self._schedule_discovery_attempt()

        return self

    @property
    def last_exception(self) -> Exception:
        '''Last exception that occurred on this device'''
        return self._last_exception

    @property
    def current_exception(self) -> Optional[Exception]:
        '''The current exception faced on this device'''
        return self._current_exception

    @current_exception.setter
    def current_exception(self, val: Exception):
        '''current exception setter'''
        self._last_exception = self._current_exception
        self._current_exception = val
        if val:
            self._exception_timestamp = int(time.time()*1000)

    @property
    def is_connected(self):
        '''Is there connectivity to the device at the transport level'''
        return self._conn is not None

    def _decrypt_pvtkey(self, pvtkey_file: str, passphrase: str) -> str:
        """Decrypt private key file"""

        keydata: str = None
        if pvtkey_file:
            try:
                keydata = asyncssh.public_key.read_private_key(pvtkey_file,
                                                               passphrase)
            except Exception as e:  # pylint: disable=broad-except
                self.logger.error(
                    f"ERROR: Unable to read private key file {pvtkey_file}"
                    f"for jump host due to {e}")

        return keydata

    def _init_service_queue(self):
        if not self._service_queue:
            self._service_queue = asyncio.Queue()

    async def _close_connection(self):
        if self.is_connected:
            if self.transport == 'ssh':
                self._conn.close()
                await self._conn.wait_closed()
            elif self.transport in ('http', 'https'):
                await self._conn.close()
        if self._tunnel:
            self._tunnel.close()
            await self._tunnel.wait_closed()

        self._conn = None
        self._tunnel = None
        self._stdin = self._stdout = self._stderr = None

    async def _terminate(self):
        self.logger.warning(
            f'Node: {self.hostname} received signal to terminate')
        await self._close_connection()
        return

    def _create_error(self, cmd) -> dict:
        data = {'error': str(self.current_exception)}
        if isinstance(self.current_exception, TimeoutError):
            status = HTTPStatus.REQUEST_TIMEOUT
        elif isinstance(self.current_exception, asyncssh.misc.ProtocolError):
            status = HTTPStatus.FORBIDDEN
        elif isinstance(self.current_exception,
                        asyncssh.misc.PermissionDenied):
            status = HTTPStatus.FORBIDDEN
        elif hasattr(self.current_exception, 'code'):
            status = self.current_exception.code
        else:
            status = -1
        return self._create_result(cmd, status, data)

    def _create_result(self, cmd, status, data, cmd_timestamp=None) -> dict:
        if self.port in [22, 80, 443]:
            # Ignore port if defaults (SSH, HTTP or HTTPS)
            addrstr = self.address
        else:
            addrstr = f'{self.address}:{self.port}'
        result = {
            "status": status,
            "timestamp": int(datetime.now(tz=timezone.utc).timestamp() * 1000),
            "cmd_timestamp": (int(cmd_timestamp * 1000) if cmd_timestamp
                              else None),
            "cmd": cmd,
            "devtype": self.devtype,
            "namespace": self.nsname,
            "hostname": self.hostname,
            "address": addrstr,
            "version": self.version,
            "data": data,
        }
        return result

    async def _post_result(self, service_callback: Callable[
                           [List[Dict], RsltToken], Awaitable[None]],
                           result: List[Dict],
                           cb_token: RsltToken):
        """This function submits the result calling the service callback, this
        is a wrapper of service callback itself, allowing to perform all the
        preliminary actions before calling the callback.

        Args:
            service_callback: async service callback
            result (List[Dict]): the result of teh command
            cb_token (RsltToken): the metadata passed between the node and the
                service.
        """
        if cb_token:
            cb_token.bootupTimestamp = self.bootupTimestamp

        await service_callback(result, cb_token)

    async def _parse_device_type_hostname(self, output, _) -> None:
        devtype = ""
        hostname = None
        version_str = '0.0.0'   # default that's possibly never used

        if output[0]["status"] == 0:
            # don't keep trying if we're connected to an unsupported dev
            devtype = 'unsupported'
            data = output[0]["data"]
            version_str = data

            if 'Arista' in data or 'vEOS' in data:
                devtype = "eos"
            elif "JUNOS " in data:
                model = re.search(r'Model:\s+(\S+)', data)
                if model:
                    if model.group(1).startswith(('mx', 'vmx')):
                        devtype = 'junos-mx'
                    elif 'qfx10' in model.group(1):
                        devtype = 'junos-qfx10k'
                    elif 'qfx' in model.group(1):
                        devtype = 'junos-qfx'
                    elif 'ex' in model.group(1):
                        devtype = 'junos-ex'
                    elif model.group(1).startswith(('srx', 'vSRX')):
                        devtype = 'junos-es'
                if not devtype:
                    devtype = "junos"
            elif 'Junos: ' in data:
                if re.search(r'-EVO\b', data):
                    devtype = 'junos-evo'
                else:
                    devtype = 'junos'
            elif "NX-OS" in data:
                devtype = "nxos"
            elif "SONiC" in data:
                devtype = "sonic"
            elif "Cisco IOS XR" in data:
                devtype = "iosxr"
            elif any(x in data for x in ["Cisco IOS XE", "Cisco IOS-XE"]):
                devtype = "iosxe"
            elif "Cisco IOS Software" in data:
                devtype = "ios"
            else:
                self.logger.info(
                    f'{self.address}: Got unrecognized device show version: '
                    f'{data}')

            if devtype.startswith("junos"):
                hmatch = re.search(r'Hostname:\s+(\S+)\n', data)
                if hmatch:
                    hostname = hmatch.group(1)
            elif devtype == "nxos":
                hgrp = re.search(r'[Dd]evice\s+name:\s+(\S+)', data)
                if hgrp:
                    hostname = hgrp.group(1)
                else:
                    hostname = self.address
            elif devtype == "eos":
                # We'll fill in the hostname when the node gets re-init
                hostname = None
            elif devtype in ["iosxe", "ios"]:
                matchval = re.search(r'(\S+)\s+uptime', output[0]['data'])
                if matchval:
                    hostname = matchval.group(1).strip()
                else:
                    hostname = self.address
            elif devtype != "iosxr":
                hgrp = re.search(r'(\S+)\s+uptime\s+is', data)
                if hgrp:
                    hostname = hgrp.group(1)
                else:
                    hostname = self.address

        elif (len(output) > 1) and (output[1]["status"] == 0):
            devtype = 'unsupported'
            data = output[1]["data"]
            if data:
                if "Cumulus Linux" in data:
                    devtype = "cumulus"
                else:
                    devtype = "linux"

                version_str = data
                # Hostname is the last line of the output
                if len(data.strip()) > 0:
                    hostname = data.splitlines()[-1].strip()

        if devtype == 'unsupported':
            if not self.current_exception:
                self.logger.info(
                    f'Unable to determine devtype for '
                    f'{self.address}:{self.port}')
                self._set_devtype(devtype, version_str)
                self._set_hostname(self.address)
                await self._close_connection()
                self.current_exception = UnknownDevtypeError()
        elif devtype:
            self.logger.warning(
                f'Detected {devtype} for {self.address}:{self.port},'
                f' {hostname}')
            self._set_devtype(devtype, version_str)
            # We don't set the hostname here because the real hostname
            # is retrieved via a different command on some platforms
            # and can contain the FQDN. The hostname stored with a
            # record needs to be one that is also used in LLDP so that we
            # can find interface peers
            self.current_exception = None

    async def _detect_node_type(self):
        '''Figure out what type of device this is: EOS, NXOS etc.

        Its only available if we're using ssh as transport
        '''

        if self.transport in ['ssh', 'local']:
            try:
                await self._get_device_type_hostname()
            except Exception:
                self.logger.exception(f'{self.address}:{self.port}: Node '
                                      'discovery failed due to exception')
                # All the exceptions related to timeouts and authentication
                # problems are already catched inside. If we get an
                # exception here, this is unexpected and most likely something
                # went wrong with the command output parsing.
                # In this case there is not point in retrying discovery, it is
                # likely a bug.
                self._retry = 0

            if not self.devtype:
                self.logger.debug(
                    f'No devtype for {self.hostname} {self.current_exception}')
                # We were not able to do the discovery, schedule a new attempt
                self._schedule_discovery_attempt()
            else:
                # IOS* closes the connection after the initial cmds
                # are executed. So close the conn at our end too
                # avoiding the initial persistent connection failure that
                # otherwise happens
                if self.devtype in ['iosxe', 'ios', 'iosxr']:
                    await self._close_connection()
                    # In this case opening and closing a connetion too quickly
                    # might cause an authentication failure. Wait some time
                    # before proceeding with the new connection
                    await asyncio.sleep(IOS_TIME_AFTER_DISCOVERY)

                # Need to initialize the node with the device-specific
                # commands
                await self._fetch_init_dev_data()
        else:
            self.logger.error(
                f'Non-SSH transport node {self.address}:{self.port} '
                'has no devtype specified. Node will not be polled')

    async def _get_device_type_hostname(self):
        """Determine the type of device we are talking to if using ssh/local"""
        # There isn't that much of a difference in running two commands versus
        # running them one after the other as this involves an additional ssh
        # setup time. show version works on most networking boxes and
        # hostnamectl on Linux systems. That's all we support today.
        await self._exec_cmd(self._parse_device_type_hostname,
                             ["show version",
                              "cat /etc/os-release && hostname"],
                             None, 'text', only_one=True)

    def _set_devtype(self, devtype: str, version_str: str) -> None:
        """Change the class based on the device type"""

        if not devtype:
            return

        if devtype == 'unsupported':
            self.devtype = devtype
            return

        if devtype not in known_devtypes():
            self.logger.error(f'An unknown devtype {devtype} is being added.'
                              f' This will cause problems. '
                              f'Node {self.address}:{self.port}')
            raise ValueError

        if self.devtype != devtype:
            self.devtype = devtype
            if self.devtype == "cumulus":
                self.__class__ = CumulusNode
            elif self.devtype == "eos":
                self.__class__ = EosNode
            elif self.devtype == "iosxe":
                # Since we need to create one single interactive session with
                # ios and iosxe, we cannot concurrently issue commands
                self.batch_size = 1
                self.__class__ = IosXENode
            elif self.devtype == "iosxr":
                self.__class__ = IosXRNode
            elif self.devtype == "ios":
                self.batch_size = 1
                self.__class__ = IOSNode
            elif self.devtype.startswith("junos"):
                self.__class__ = JunosNode
            elif self.devtype == "nxos":
                self.__class__ = NxosNode
            elif self.devtype.startswith("sonic"):
                self.__class__ = SonicNode
            elif self.devtype == "panos":
                self.__class__ = PanosNode
            elif self.devtype == "routeros":
                self.__class__ = RouterosNode
            elif self.devtype == "linux":
                self.__class__ = LinuxNode

        # Now invoke the class specific NOS version extraction
        if version_str:
            self._extract_nos_version(version_str)

    def _set_hostname(self, hostname=None):
        '''Set node hostname'''
        if hostname:
            self.hostname = hostname

    async def _init_jump_host_connection(
            self,
            options: asyncssh.SSHClientConnectionOptions) -> None:
        """Initialize jump host connection if necessary

        Args:
            options (asyncssh.SSHClientConnectionOptions): non-jump host opt
        """

        if self._tunnel:
            return

        if self.jump_host_key:
            jump_host_options = asyncssh.SSHClientConnectionOptions(
                client_keys=self.jump_host_key,
                connect_timeout=self.connect_timeout,
            )

            if self.ignore_known_hosts:
                jump_host_options = asyncssh.SSHClientConnectionOptions(
                    options=jump_host_options,
                    known_hosts=None
                )
            if self.ssh_config_file:
                jump_host_options = asyncssh.SSHClientConnectionOptions(
                    options=jump_host_options,
                    config_file=[self.ssh_config_file]
                )
        else:
            jump_host_options = options

        try:
            if self.jump_host:
                self.logger.info(
                    'Using jump host: %s, with username: %s, and port: %s',
                    self.jump_host, self.jump_user, self.jump_port
                )
                self._tunnel = await asyncssh.connect(
                    self.jump_host, port=self.jump_port,
                    options=jump_host_options, username=self.jump_user)
                self.logger.info(
                    'Connection to jump host %s succeeded', self.jump_host)

        except Exception as e:  # pylint: disable=broad-except
            self.logger.error(
                f'Cannot connect to jump host: {self.jump_host} ({e})')
            self.current_exception = e
            self._conn = None
            self._tunnel = None

    def _init_ssh_options(self) -> asyncssh.SSHClientConnectionOptions:
        """Build out the asycnssh options as specified by user config

        This is a routine because its used in multiple places.
        Returns:
            asyncssh.SSHClientConnectionOptions: [description]
        """
        options = asyncssh.SSHClientConnectionOptions(
            connect_timeout=self.connect_timeout,
            username=self.username,
            agent_identities=self.pvtkey if self.pvtkey else None,
            client_keys=self.pvtkey if self.pvtkey else None,
            password=self.password if not self.pvtkey else None,
            kex_algs='+diffie-hellman-group1-sha1',  # for older boxes
            encryption_algs='+aes256-cbc',           # for older boxes
        )
        if self.ignore_known_hosts:
            options = asyncssh.SSHClientConnectionOptions(
                options=options,
                known_hosts=None,
            )
        if self.ssh_config_file:
            options = asyncssh.SSHClientConnectionOptions(
                options=options,
                config=[self.ssh_config_file],
            )

        return options

    async def _init_ssh(self, init_dev_data=True, use_lock=True) -> None:
        '''Setup a persistent SSH connection to our node. This function is a
        wrapper for `_ssh_connect()` and  handles concurrent calls and
        multiple attempts in case of failure.
        It perform at most `self.CONNECTION_ATTEMPTS` connection attempts
        blocking all the pending commands. If after all the attempts, it does
        not succeed in creating the new connection, the function return and
        schedule a time for the next set of attempts.
        All the calls before this time will fail without even trying.

        In some cases such as IOSXE/XR, this may not actually setup a
        persistent SSH session, but does the basics of setting one up.

        use_lock is a critical parameter to avoid deadlocks. If too
        many services attempt to init_ssh at the same time, we'll cause
        much heartache. So, we acquire a lock to ensure this is done only
        once.

        However, when the calling party has additional work to do, the
        caller MUST acquire the lock and pass use_lock=False. And the
        caller MUST ensure they release the lock.
        '''
        if (self._retry and (not self.is_connected or self._is_connecting)
                and time.time() > self._connect_again_at):
            someone_tried = False
            if use_lock:
                # We need to check whether someone is already attempting a
                # connection. If so wait for the result and return.
                if self._conn_lock.locked():
                    someone_tried = True
                await self._conn_lock.acquire()

            # Someone else may have already succeeded in getting the SSH conn
            # or tried without any success
            if someone_tried or self.is_connected or not self._retry:
                if use_lock:
                    self._conn_lock.release()
                return

            self._is_connecting = True
            attempts = 0
            backoff_period = (self.CONN_INITIAL_BACKOFF_SLOW if self.slow_host
                              else self.CONN_INITIAL_BACKOFF)
            try:
                while not self.is_connected:
                    prev_auth_retry = self._retry
                    await self._ssh_connect()

                    if self.is_connected:
                        self.logger.info('Connection succeeded via SSH for '
                                         f'{self.hostname}')
                        break

                    # As we want to do all the maximum authentication attempts,
                    # reduce `attempts` only if the reason is not an
                    # authentication error
                    if prev_auth_retry == self._retry:
                        attempts += 1

                    if not self._retry or attempts >= self.CONNECTION_ATTEMPTS:
                        break

                    # Wait a backoff time and retry with the connection
                    await asyncio.sleep(backoff_period)
                    backoff_period *= 2
                    backoff_period = min(backoff_period, 120)

                # We need to be sure that devtype is set, otherwise the
                # _fetch_dev_data function is not implemented and will raise.
                # Moreover we want to be connected if we call this function
                if self.is_connected:
                    self._connect_again_at = 0
                    if init_dev_data and self.devtype:
                        await self._fetch_init_dev_data(reconnect=False)
                elif self.devtype and self._retry:
                    # If we are not able to connect after all the previous
                    # attempts
                    # wait some time before the next attempts.
                    # If we don't know the devtype we want to follow the device
                    # init scheduling, so skip.
                    wait_time = max(self.MIN_WAIT_TIME_CONN_FAIL,
                                    backoff_period * 3)
                    self._connect_again_at = time.time() + wait_time
                    next_time = datetime.fromtimestamp(self._connect_again_at)
                    logger.info(
                        f'Connection to {self.address}:{self.port} will be '
                        f'retried from {next_time}'
                    )
            finally:
                self._is_connecting = False
                if use_lock:
                    self._conn_lock.release()

    async def _ssh_connect(self):
        """Create a new SSH connection with the node. The function just creates
        the new connection without handling concurrent calls or an already
        opened connection. Useful to be overridden when the node requires
        specific operations to set up a new SSH connection (i.e. IOSXE, IOSXR).
        To safely create a new connection always call `_init_ssh()`.
        """
        options = self._init_ssh_options()
        if self.jump_host and not self._tunnel:
            await self._init_jump_host_connection(options)
            if not self._tunnel:
                return

        async with self._cmd_pacer.wait():
            try:
                if self._tunnel:
                    self._conn = await self._tunnel.connect_ssh(
                        self.address, port=self.port,
                        username=self.username,
                        options=options)
                else:
                    self._conn = await asyncssh.connect(
                        self.address,
                        username=self.username,
                        port=self.port,
                        options=options)
                self.logger.info(
                    f"Connected to {self.address}:{self.port} at "
                    f"{time.time()}")
                # Reset authentication fail attempt on success
                self._retry = self._max_retries_on_auth_fail
            except Exception as e:  # pylint: disable=broad-except
                if isinstance(e, asyncssh.HostKeyNotVerifiable):
                    self.logger.error(
                        f'Unable to connect to {self.address}: {self.port}'
                        ', host key is unknown. If you do not need to '
                        ' verify the host identity, add '
                        '"ignore-known-hosts: True" in the device section '
                        'of the inventory')
                elif isinstance(e, asyncssh.misc.PermissionDenied):
                    self._retry -= 1
                    error_msg = f'Authentication failed to {self.address} '
                    if not self._retry:
                        error_msg += ('Not retrying to avoid locking out '
                                      'user. Please restart poller with '
                                      'proper authentication.')
                    self.logger.error(f'{error_msg}: {e}')

                else:
                    self.logger.error('Unable to connect to '
                                      f'{self.address}:{self.port}, {e}, '
                                      f'{type(e)}')
                self.current_exception = e
                await self._close_connection()
                self._conn = None

    async def _init_rest(self, init_dev_data=True):
        """Create rest session and initialize the device data. This function
        handles concurrency and retries.

        Args:
            init_dev_data (bool, optional): Initialize the device data after
                connection. Defaults to True.
        """
        if (self._retry and (not self.is_connected or self._is_connecting)
                and time.time() > self._connect_again_at):
            someone_tried = False
            # We need to check whether someone is already attempting a
            # connection. If so wait for the result and return.
            if self._conn_lock.locked():
                someone_tried = True
            await self._conn_lock.acquire()

            # Someone else may have already succeeded in getting the SSH conn
            # or tried without any success
            if someone_tried or self.is_connected or not self._retry:
                self._conn_lock.release()
                return

            self._is_connecting = True
            backoff_period = (self.CONN_INITIAL_BACKOFF_SLOW if self.slow_host
                              else self.CONN_INITIAL_BACKOFF)
            try:
                await self._rest_connect()

                # We need to be sure that devtype is set, otherwise the
                # _fetch_dev_data function is not implemented and will raise.
                # Moreover we want to be connected if we call this function
                if self.is_connected:
                    self._connect_again_at = 0
                    if init_dev_data:
                        await self._fetch_init_dev_data(reconnect=False)
                elif self._retry:
                    # If we are not able to create a session
                    # If we don't know the devtype we want to follow the device
                    # init scheduling, so skip.
                    wait_time = max(self.MIN_WAIT_TIME_CONN_FAIL,
                                    backoff_period * 3)
                    self._connect_again_at = time.time() + wait_time
                    next_time = datetime.fromtimestamp(self._connect_again_at)
                    logger.info(
                        f'Connection to {self.address}:{self.port} will be '
                        f'retried from {next_time}'
                    )
            finally:
                self._is_connecting = False
                self._conn_lock.release()

    @abstractmethod
    async def _rest_connect(self):
        """Creates a http session to communicate with the node. This function
        doesn't handle concurrency and already existing connections and it's
        useful to be overridden when the node requires specific operations.
        To safely create a new session always call `_init_rest()`.
        """
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    # pylint: disable=unused-argument
    async def _local_gather(self, service_callback: Callable,
                            cmd_list: List[str], cb_token: RsltToken,
                            oformat: str, timeout: int):
        """Use local command execution to execute the commands requested

        This function takes the raw list of commands to execute on the device
        locally and calls the callback function with the data returned.

        Args:
            service_callback: The callback fn to call when we have the data
                for the commands requested (or error for any given command)
            cmd_list: The list of commands to be executed on the remote device
            cb_token: The callback token to be returned to the callback fn
            oformat: The output format we're expecting the data in: text, json
                or mixed
            timeout: How long to wait for the commands to complete, in secs
            only_one: Run till the first command in the list succeeds and
                then return
        """
        result = []
        for cmd in cmd_list:
            proc = await asyncio.create_subprocess_shell(cmd, stdout=PIPE,
                                                         stderr=PIPE)

            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=self.cmd_timeout)

                if not proc.returncode:
                    d = stdout.decode('ascii', 'ignore')
                    result.append(self._create_result(
                        cmd, proc.returncode, d))
                else:
                    d = stderr('ascii', 'ignore')
                    result.append(self._create_error(cmd))

            except asyncio.TimeoutError as e:
                self.current_exception = e
                result.append(self._create_error(cmd))

        await self._post_result(service_callback, result, cb_token)

    def _schedule_discovery_attempt(self):
        """Schedule a new attempt for the node discovery
        """
        # Add an additional offset to avoid all the nodes retry all together
        offset = (random.randint(0, 1000) / 1000)
        self.backoff = min(600, self.backoff * 2) + offset
        self.init_again_at = time.time() + self.backoff

        next_time = datetime.fromtimestamp(self.init_again_at)
        logger.info(
            f'Discovery of {self.address}:{self.port} will be retried '
            f'from {next_time}'
        )

    # pylint: disable=unused-argument
    async def _ssh_gather(self, service_callback: Callable,
                          cmd_list: List[str], cb_token: RsltToken,
                          oformat: str, timeout: int, reconnect: bool,
                          only_one: bool = False):
        """Use SSH to execute the commands requested

        This function takes the raw list of commands to execute on the device
        via SSH and calls the callback function with the data returned.

        Args:
            service_callback: The callback fn to call when we have the data
                for the commands requested (or error for any given command)
            cmd_list: The list of commands to be executed on the remote device
            cb_token: The callback token to be returned to the callback fn
            oformat: The output format we're expecting the data in: text, json
                or mixed
            timeout: How long to wait for the commands to complete, in secs
            reconnect: retry connection if the node is disconnected
            only_one: Run till the first command in the list succeeds and
                then return
        """
        result = []

        if cmd_list is None:
            await self._post_result(service_callback, result, cb_token)

        if not self.is_connected or self._is_connecting:
            if reconnect:
                await self._init_ssh()
            if not self.is_connected:
                self.logger.error(
                    f'Unable to connect to node {self.address}:{self.port}'
                    f'. While executing: {cmd_list}')
                for cmd in cmd_list:
                    result.append(self._create_error(cmd))
                await self._post_result(service_callback, result, cb_token)
                return

        timeout = timeout or self.cmd_timeout
        async with self._cmd_pacer.wait(self.per_cmd_auth):
            for cmd in cmd_list:
                try:
                    if self.slow_host:
                        await asyncio.sleep(self.SLEEP_BET_CMDS_SLOW)

                    cmd_timestamp = time.time()
                    output = await asyncio.wait_for(self._conn.run(cmd),
                                                    timeout=timeout)
                    if self.current_exception:
                        self.logger.info(
                            '%s recovered from previous exception',
                            self.hostname)
                        self.current_exception = None
                    result.append(self._create_result(
                        cmd, output.exit_status, output.stdout, cmd_timestamp))
                    if (output.exit_status == 0) and only_one:
                        break
                except Exception as e:
                    self.current_exception = e
                    result.append(self._create_error(cmd))
                    if not isinstance(e, asyncio.TimeoutError):
                        self.logger.error(
                            "%s output for %s failed due to %s", cmd,
                            self.hostname, e)
                        await self._close_connection()
                    else:
                        self.logger.error(
                            "%s output for %s failed due to timeout", cmd,
                            self.hostname)

                    break

        await self._post_result(service_callback, result, cb_token)

    async def _exec_cmd(self, service_callback, cmd_list, cb_token,
                        oformat='json', timeout=None, only_one=False,
                        reconnect=True):
        '''Routine to execute a given set of commands on device

        if only_one is True, commands are executed until the first one that
        succeeds, and the rest are ignored.
        '''
        if self.transport == "ssh":
            await self._ssh_gather(service_callback, cmd_list, cb_token,
                                   oformat, timeout, reconnect, only_one)
        elif self.transport in ("http", "https"):
            await self._rest_gather(service_callback, cmd_list,
                                    cb_token, oformat, timeout, reconnect)
        elif self.transport == "local":
            await self._local_gather(service_callback, cmd_list,
                                     cb_token, oformat, timeout)
        else:
            self.logger.error(
                "Unsupported transport %s for node %s",
                self.transport, self.hostname)
        return

    # pylint: disable=too-many-nested-blocks
    async def _exec_service(self, service_callback, svc_defn: dict,
                            cb_token: RsltToken):
        '''Routine that determines cmdlist to be executed for given service

        And invokes appropriate transport routine to execute the cmds and
        return the data to the service that requested it.
        '''
        result = []  # same type as gather function
        cmd = None

        # If the service provided no service definition, something really
        # wrong happend. Raise an exception to stop polling.
        if not svc_defn:
            raise PollingError(f'The {cb_token.service} service did not '
                               'provide any service definition')

        try:
            if (not self.devtype and self._retry
                    and self.init_again_at < time.time()):
                # When we issue bunch of commands multiple tasks might try to
                # perform the discovery all together, we need only one of them
                # trying to perform the discovery, all the others can fail
                if not self._discovery_lock.locked():
                    async with self._discovery_lock:
                        await self._detect_node_type()

            # As after the discovery we call the _init_dev_data() devtype might
            # be set but the devdata is still not intialized, so discovery is
            # still pending. In this case we need to fail
            if (not self.devtype
                    or (self.devtype and self._discovery_lock.locked())):
                result.append(self._create_error(svc_defn.get("service", "-")))
                return await self._post_result(
                    service_callback, result, cb_token)

            if self.devtype == 'unsupported':
                # Service code 418 means I'm a teapot in http status codes
                # in other words, I won't brew coffee because I'm a teapot
                result.append(self._create_result(
                    svc_defn, 418, "No service definition"))
                self.error_svcs_proc.add(svc_defn.get("service"))
                return await self._post_result(
                    service_callback, result, cb_token)

            self.svcs_proc.add(svc_defn.get("service"))
            use = svc_defn.get(self.hostname, None)
            if not use:
                use = svc_defn.get(self.devtype, {})
            if not use:
                if svc_defn.get("service") not in self.error_svcs_proc:
                    res = self._create_result(svc_defn,
                                              HTTPStatus.NOT_FOUND,
                                              "No service definition")
                    result.append(res)
                    self.error_svcs_proc.add(svc_defn.get("service"))
                return await self._post_result(
                    service_callback, result, cb_token)

            # TODO This kind of logic should be encoded in config and node
            # shouldn't have to know about it
            if "copy" in use:
                use = svc_defn.get(use.get("copy"))

            if use:
                if isinstance(use, list):
                    # There's more than one version here, we have to pick ours
                    for item in use:
                        if item.get('version', '') != "all":
                            os_version = item['version']
                            opdict = {'>=': operator.ge, '<=': operator.le,
                                      '>': operator.gt, '<': operator.lt,
                                      '=': operator.eq, '!=': operator.ne}
                            op = operator.eq

                            for elem, val in opdict.items():
                                if os_version.startswith(elem):
                                    os_version = os_version.replace(
                                        elem, '').strip()
                                    op = val
                                    break

                            if op(version_parse.LegacyVersion(self.version),
                                    version_parse.LegacyVersion(os_version)):
                                cmd = item.get('command', None)
                                use = item
                                break
                        else:
                            cmd = item.get("command", None)
                            use = item
                            break
                else:
                    cmd = use.get("command", None)

            if not cmd:
                result.append(self._create_result(
                    svc_defn, HTTPStatus.NOT_FOUND, "No service definition"))
                self.error_svcs_proc.add(svc_defn.get("service"))
                return await self._post_result(
                    service_callback, result, cb_token)

            oformat = use.get('format', 'json')
            if not isinstance(cmd, list):
                if use.get('textfsm'):
                    oformat = 'text'
                cmdlist = [cmd]
            else:
                # TODO: Handling format for the multiple cmd case
                cmdlist = [x.get('command', '') for x in cmd]

            await self._exec_cmd(service_callback, cmdlist, cb_token,
                                 oformat=oformat, timeout=cb_token.timeout)
        except Exception as e:
            # Here we need to catch any uncatched exception as if the node
            # does not return any answer to the service, it will never schedule
            # the service again
            logger.exception(f'{self.address}:{self.port} exception raised '
                             f'while executing the {cb_token.service} '
                             'service.')
            self.current_exception = e
            if cmd:
                if not isinstance(cmd, list):
                    result.append(self._create_error(cmd))
                else:
                    for c in cmd:
                        result.append(self._create_error(c.get('command', '')))
            else:
                result.append(self._create_error(''))

            await self._post_result(service_callback, result, cb_token)

    async def _fetch_init_dev_data(self, reconnect=True):
        """Start data fetch to initialize the class with specific device attrs

        This function is a wrapper which calls the specific implementation for
        the devtype we are polling.
        """
        # If we are already fetching the device data directly return
        if self._fetching_dev_data:
            return

        # The _fetching_dev_data allows us to tell that we are already fetching
        # the device data, so if we establish a new connection, we should not
        # call that function again
        self._fetching_dev_data = True
        try:
            await self._fetch_init_dev_data_devtype(reconnect)
        finally:
            self._fetching_dev_data = False

    @abstractmethod
    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        """Start data fetch to initialize the class with specific device attrs

        This function initiates the process of fetching critical pieces
        of info about the device such as version, os type and hostname.
        The version string is specifically used to identify which command
        needs to be executed on a device.

        This is where the list of commands specific to the device for
        extracting the said info is specified.

        Args:
            reconnect (bool): try connection if the poller is not connected to
                the device.
        """
        raise NotImplementedError(
            f'{self.address}: _fetch_init_dev_data_devtype not implmeneted in '
            'base Node class')

    async def _parse_init_dev_data(self, output: List,
                                   cb_token: RsltToken) -> None:
        """Parse the version, uptime and hostname info from the output

        This function is a wrapper which calls the specific implementation for
        the devtype we are polling.
        """
        # Check whether all the commands has been successful
        failed_commands = [out for out in output
                           if out['status'] not in [0, 200]]
        if failed_commands:
            # Get the reason for the failure of the commands
            fail_reason = ''
            for cmd in failed_commands:
                fail_reason += (f"Cmd `{cmd['cmd']}` failed with reason: "
                                f"{cmd['data']}. ")

            # Schedule a new connection attempt to retry the discovery of the
            # node
            min_wait_time = (self.MIN_WAIT_TIME_DATA_INIT_FAIL_SLOW
                             if self.slow_host
                             else self.MIN_WAIT_TIME_DATA_INIT_FAIL)
            wait_time = random.randint(min_wait_time, min_wait_time + 30)

            self._connect_again_at = time.time() + wait_time
            if self.is_connected:
                await self._close_connection()

            next_time = datetime.fromtimestamp(self._connect_again_at)
            logger.warning(
                f'{self.address}:{self.port} unable to initialize the device '
                f'data. {fail_reason} Disconnecting and scheduling '
                f'another connection attempt from {next_time}.')
        else:
            await self._parse_init_dev_data_devtype(output, cb_token)

    @abstractmethod
    async def _parse_init_dev_data_devtype(self, output: List,
                                           cb_token: RsltToken) -> None:
        """Parse the version, uptime and hostname info from the output

        This function is the callback that extracts the uptime and hostname
        from the data fetched from the device. This function calls the device
        specific version extraction function to extract the version.

        Args:
            output: The list of outputs, one per command specified
            cb_token: The callback token we passed to the data fetcher function
        """
        raise NotImplementedError(
            f'{self.address}: parsing init base Node class')

    @abstractmethod
    def _extract_nos_version(self, data: str) -> str:
        """Extract the version string from the output passed

        Args:
            data: The output of the command to search for the version
                string

        Returns:
            The version as a string
        """
        raise NotImplementedError(
            f'{self.address}: extracting NOS in init base Node class')

    @abstractmethod
    async def _rest_gather(self, service_callback: Callable,
                           cmd_list: List[str], cb_token: RsltToken,
                           oformat: str = "json", timeout: int = None,
                           reconnect=True):
        """Use HTTP(s) to execute the commands requested

        This function takes the raw list of commands to execute on the device
        via a REST API and calls the callback function with the data returned.

        Args:
            service_callback: The callback fn to call when we have the data
                for the commands requested (or error for any given command)
            cmd_list: The list of commands to be executed on the remote device
            cb_token: The callback token to be returned to the callback fn
            oformat: The output format we're expecting the data in: text, json
                or mixed
            timeout: How long to wait for the commands to complete, in secs
            only_one: Run till the first command in the list succeeds and
                then return
        """
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    def post_commands(self, service_callback: Callable, svc_defn: Dict,
                      cb_token: RsltToken):
        """Post commands to the device for servicing

        Whenever any user of a device wishes to issue a command to
        this device, they call this function with a list of commands
        to be executed, and a callback function that is invoked when
        the commands have been executed and either there's an error or
        data is returned. Multiple commands imply the result contains
        a list of responses, one for each command that was passed. The
        result itself is a dictionary which includes the command for
        which this is the result. If the user wishes to have a token
        returned to the callback function, they can pass that via the
        cb_token parameter.

        Args:
            service_callback: The callback function
            svc_defn: The service definition file from which the
                appropriate command will be extracted for the device
            cb_token: The callback token to be passed to the callback
                function
        """
        if cb_token:
            cb_token.nodeQsize = self._service_queue.qsize()
        self._service_queue.put_nowait([service_callback, svc_defn, cb_token])

    async def run(self):
        '''Main workhorse routine for Node

        Waits for services to be executed on node via service queue,
        and executes them.
        '''

        tasks = []
        try:
            while True:
                while len(tasks) < self.batch_size:

                    request = await self._service_queue.get()

                    if request:
                        callback, service_dfn, token = request
                        tasks.append(asyncio.create_task(
                            self._exec_service(callback, service_dfn, token)
                        ))
                        self.logger.debug(
                            f"Scheduling {token.service} for execution")
                    if self._service_queue.empty():
                        break

                if tasks:
                    completed, pending = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_COMPLETED)

                    # Check whether the completed tasks raised an
                    # uncaught exception, as at this point there might be a
                    # service not rescheduled. So, instead of keeping the
                    # poller in an inconsistent state we raise the exception.
                    # We don't expect it to be common but when it happens we
                    # want to notice it.
                    for c in completed:
                        if raised_exp := c.exception():
                            raise raised_exp

                    tasks = list(pending)
        except asyncio.CancelledError:
            await self._terminate()
            return


class EosNode(Node):
    '''EOS Node specific implementation'''

    async def _rest_connect(self):
        '''Check that connectivity and authentication works'''

        timeout = aiohttp.ClientTimeout(self.cmd_timeout)

        auth = aiohttp.BasicAuth(self.username,
                                 password=self.password or 'vagrant')
        url = f"https://{self.address}:{self.port}/command-api"

        try:
            self._conn = aiohttp.ClientSession(
                auth=auth, timeout=timeout,
                connector=aiohttp.TCPConnector(ssl=False))
            async with self._conn.post(url, timeout=timeout) as response:
                _ = response.status
        except Exception as e:
            self.logger.error(
                f'Unable to connect to {self.address}:{self.port}, '
                f'error: {str(e)}')

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):

        if self.transport == 'https':
            cmdlist = ["show version", "show hostname"]
        else:
            cmdlist = ["show version|json", "show hostname|json"]
        await self._exec_cmd(self._parse_init_dev_data, cmdlist,
                             None, reconnect=reconnect)

    async def _ssh_gather(self, service_callback, cmd_list, cb_token, oformat,
                          timeout, reconnect, only_one=False):
        """Use SSH to execute the commands requested

        This function takes the raw list of commands to execute on the device
        via SSH and calls the callback function with the data returned.

        Args:
            service_callback: The callback fn to call when we have the data
                for the commands requested (or error for any given command)
            cmd_list: The list of commands to be executed on the remote device
            cb_token: The callback token to be returned to the callback fn
            oformat: The output format we're expecting the data in: text, json
                or mixed
            timeout: How long to wait for the commands to complete, in secs
            only_one: Run till the first command in the list succeeds and
                then return
        """
        # We need to add the JSON option for all commands that support JSON
        # output since the command provided assumes REST API
        newcmd_list = []
        for cmd in cmd_list:
            if (oformat == "json") and not cmd.endswith('json'):
                cmd += '| json'

            newcmd_list.append(cmd)

        return await super()._ssh_gather(service_callback, newcmd_list,
                                         cb_token, oformat, timeout,
                                         reconnect, only_one)

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):

        result = []
        if not cmd_list:
            return result

        if not self.is_connected or self._is_connecting:
            if reconnect:
                await self._init_rest()
            if not self.is_connected:
                self.logger.error(
                    f'Unable to connect to node {self.address}:{self.port}'
                    f'. While executing: {cmd_list}')
                for cmd in cmd_list:
                    result.append(self._create_error(cmd))
                await self._post_result(service_callback, result, cb_token)
                return

        timeout = aiohttp.ClientTimeout(timeout or self.cmd_timeout)

        now = int(time.time() * 1000)
        data = {
            "jsonrpc": "2.0",
            "method": "runCmds",
            "id": int(now),
            "params": {"version": 1, "format": oformat, "cmds": cmd_list},
        }
        headers = {"Content-Type": "application/json"}
        if self.port:
            url = "https://{}:{}/command-api".format(self.address, self.port)
        else:
            url = "https://{}:{}/command-api".format(self.address, self.port)

        output = []
        status = 200  # status OK

        async with self._cmd_pacer.wait(self.per_cmd_auth):
            try:
                self.logger.info(
                    f'{self.address}:{self.port} exec: {cmd_list}')
                async with self._conn.post(url, json=data,
                                           timeout=timeout,
                                           headers=headers) as response:
                    status = response.status
                    if status == HTTPStatus.OK:
                        json_out = await response.json()
                        if "result" in json_out:
                            output.extend(json_out["result"])
                        else:
                            output.extend(
                                json_out["error"].get('data', []))

                        for i, cmd in enumerate(cmd_list):
                            data = (output[i] if isinstance(output, list)
                                    else output)
                            result.append(
                                self._create_result(
                                    cmd, status, data, now / 1000)
                            )
                    else:
                        for cmd in cmd_list:
                            result.append(self._create_error(cmd))
                        self.logger.error(
                            f'{self.transport}://{self.hostname}:'
                            f'{self.port}: Commands failed due to '
                            f'{response.status}')
            except Exception as e:
                self.current_exception = e
                for cmd in cmd_list:
                    result.append(self._create_error(cmd))
                self.logger.error(
                    f"{self.transport}://{self.hostname}:{self.port}: Unable "
                    f"to communicate with node due to {str(e)}")

        await self._post_result(service_callback, result, cb_token)

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:

        if output[0]["status"] == 0 or output[0]["status"] == 200:
            if self.transport == 'ssh':
                try:
                    data = json.loads(output[0]["data"])
                except json.JSONDecodeError:
                    self.logger.error(
                        f'nodeinit: Error decoding JSON for '
                        f'{self.address}:{self.port}')
                    return
            else:
                data = output[0]["data"]
            self.bootupTimestamp = int(data["bootupTimestamp"])
            self._extract_nos_version(data)
            if not self.version:
                self.logger.error(f'nodeinit: Error getting version for '
                                  f'{self.address}: {self.port}')

        if (len(output) > 1) and (output[1]["status"] in [0, 200]):
            if self.transport == 'ssh':
                try:
                    data = json.loads(output[1]["data"])
                except json.JSONDecodeError:
                    self.logger.error(
                        f'nodeinit: Error decoding JSON for '
                        f'{self.address}:{self.port}')
                    return
            else:
                data = output[1]["data"]
            self.hostname = data["fqdn"]

    def _extract_nos_version(self, data) -> None:
        # < 4.27 or so, the cases were different.
        if isinstance(data, str):
            match = re.search(r'Software Image Version:\s+(\S+)', data,
                              re.IGNORECASE)
            if match:
                self.version = match.group(1).strip()
            else:
                self.logger.warning(
                    f'Cannot parse version from {self.address}:{self.port}')
                self.version = "all"
        else:
            self.version = data['version']


class CumulusNode(Node):
    '''Cumulus Node specific implementation'''

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        """Fill in the boot time of the node by executing certain cmds"""
        await self._exec_cmd(self._parse_init_dev_data,
                             ["cat /proc/stat | grep btime | grep -o '[0-9]*'",
                              "hostname",
                              "cat /etc/os-release"], None, 'text',
                             reconnect=reconnect)

    async def _parse_init_dev_data_devtype(self, output, _) -> None:
        """Parse the uptime command output"""

        if output[0]["status"] == 0:
            self.bootupTimestamp = int(output[0]["data"])
        if (len(output) > 1) and (output[1]["status"] == 0):
            data = output[1].get("data", '')
            hostname = data.splitlines()[0].strip()
            self.hostname = hostname

        if (len(output) > 2) and (output[2]["status"] == 0):
            data = output[2].get("data", '')
            self._extract_nos_version(data)

    def _extract_nos_version(self, data: str) -> None:
        """Extract the version from the output of /etc/os-release

        Args:
            data (str): output of show version

        Returns:
            str: version
        """
        version_str = re.search(r'VERSION_ID=(\S+)', data)
        if version_str:
            self.version = version_str.group(1).strip()
        else:
            self.version = "all"
            self.logger.error(
                f'Cannot parse version from {self.address}:{self.port}')


class LinuxNode(CumulusNode):
    '''Linux server node'''

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')


class IosXRNode(Node):
    '''IOSXR Node specific implementation'''

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        """Fill in the boot time of the node by executing certain cmds"""
        await self._exec_cmd(self._parse_init_dev_data,
                             ["show version", "show run hostname"],
                             None, 'text', reconnect=reconnect)

    async def _ssh_connect(self):
        """Connect to an IOSXR device, the standard `_ssh_connect()` is not
        enough as we need to start a neverending process to keep persistent
        ssh.

        IOS XR's ssh is fragile and archaic. It doesn't support sending
        multiple commands over a single SSH connection as most other devices
        do and this may not be the only one. The bug is mentioned in
        https://github.com/ronf/asyncssh/issues/241.
        """
        await super()._ssh_connect()

        # Create a persistent ssh connection
        if self.is_connected and not self._long_proc:
            try:
                self._long_proc = await self._conn.create_process(
                    'run tail -s 3600 -f /etc/version', stdout=DEVNULL,
                    stderr=DEVNULL)
                self.logger.info(
                    f'Persistent SSH present for {self.hostname}')
            except Exception as e:
                if isinstance(e, asyncssh.misc.PermissionDenied):
                    self._retry -= 1
                self.current_exception = e
                self.logger.error('Unable to create persistent SSH session'
                                  f' for {self.hostname} due to {str(e)}')
                await self._close_connection()
                self._long_proc = None

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:
        '''Parse the version for uptime and hostname'''
        if output[0]["status"] == 0:
            data = output[0]['data']
            timestr = re.search(r'uptime is (.*)\n', data)
            if timestr:
                timestr = timestr.group(1)
                self.bootupTimestamp = parse_relative_timestamp(
                    timestr, output[0]['cmd_timestamp'] / 1000)
            else:
                self.logger.error(
                    f'Cannot parse uptime from {self.address}:{self.port}')
                self.bootupTimestamp = -1

            self._extract_nos_version(data)

        if (len(output) > 1) and (output[1]["status"] == 0):
            data = output[1]['data']
            hostname = re.search(r'hostname (\S+)', data.strip())
            if hostname:
                self.hostname = hostname.group(1)
                self.logger.error(f'set hostname of {self.address}:{self.port}'
                                  f' to {hostname.group(1)}')

    def _extract_nos_version(self, data) -> None:
        match = re.search(r'Version\s+:\s+ (\S+)', data)
        if match:
            self.version = match.group(1).strip()
        else:
            self.logger.warning(
                f'Cannot parse version from {self.address}:{self.port}')
            self.version = "all"


class IosXENode(Node):
    '''IOS-XE Node-sepcific telemetry gather implementation'''
    IOS_DEFAULT_PROMPT = ('>', '#')  # devtype specific termination sequence

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        """Fill in the boot time of the node by executing certain cmds"""
        await self._exec_cmd(self._parse_init_dev_data,
                             ["show version"], None, 'text',
                             reconnect=reconnect)

    async def _ssh_connect(self):
        """Connect to an IOSXR device, the standard `_ssh_connect()` is not
        enough as we need to start an interactive session for XE.
        """
        await super()._ssh_connect()
        self.prompt = self.IOS_DEFAULT_PROMPT

        if self.is_connected and not self._stdin:
            self.logger.info(
                f'Trying to create Persistent SSH for {self.hostname}')
            async with self._cmd_pacer.wait(self.per_cmd_auth):
                try:
                    self._stdin, self._stdout, self._stderr = \
                        await self._conn.open_session(term_type='xterm')
                    self.logger.info(
                        f'Persistent SSH created for {self.hostname}')

                    output = await self.wait_for_prompt()
                    if 'suzieq timeout' in output:
                        raise TimeoutError(
                            'Did not receive > or # prompt before privilege '
                            'escalation')

                    if output.strip().endswith('>'):
                        if await self._handle_privilege_escalation() == -1:
                            self.logger.error(f'{self.address}:{self.port}: '
                                              'Privilege escalation failed')
                            await self._close_connection()
                            self._conn = None
                            self._stdin = None
                            self._retry -= 1
                            return

                    # Set the terminal length to 0 to avoid paging
                    self.logger.info(
                        f'{self.hostname} set terminal length to 0')
                    self._stdin.write('terminal length 0\n')
                    try:
                        output = await asyncio.wait_for(
                            self._stdout.readuntil(self.prompt),
                            90)
                    except TimeoutError:
                        raise TimeoutError(
                            'Unable to set the terminal length to 0, did not '
                            'receive prompt.')
                    self.logger.info(
                        f'{self.hostname} set terminal length to 0: DONE')
                    # Reset number of retries on successful auth
                    self._retry = self._max_retries_on_auth_fail
                except Exception as e:
                    if isinstance(e, asyncssh.misc.PermissionDenied):
                        self._retry -= 1
                    self.current_exception = e
                    self.logger.error('Unable to create persistent SSH session'
                                      f' for {self.hostname} due to {str(e)}')
                    await self._close_connection()
                    return

    async def _handle_privilege_escalation(self) -> int:
        '''Escalata privilege if necessary

        Returns 0 on success, -1 otherwise'''

        self.logger.info(
            f'Privilege escalation required for {self.hostname}')
        self._stdin.write('enable\n')
        output = await self.wait_for_prompt(('Password:', '%'))
        if '%' in output:
            self.logger.error('Privilege escalation failed, Aborting')
            self.current_exception = PollingError(
                'Privilege Escalation Failed')
            return -1

        if self.enable_password:
            self._stdin.write(self.enable_password + '\n')
        else:
            self._stdin.write(self.password + '\n')

        output = await self.wait_for_prompt()
        if (output in ['suzieq timeout', 'Password:'] or
                output.strip().endswith('>')):
            self.logger.error(
                f'{self.address}:{self.port} Privilege escalation failed, '
                'Aborting connection')
            return -1

        self.logger.info(f'Privilege escalation succeeded for {self.hostname}')
        return 0

    async def wait_for_prompt(self, prompt: str = None,
                              timeout: int = 90) -> str:
        """Wait for specified prompt upto timeout duration

        Since we're waiting for a prompt, we want to not wait forever.
        asyncssh's readuntil doesn't take a timeout parameter as of
        2.9.0. So, instead of adding a asyncio.waitfor everywhere, we
        just call this routine. By default, we wait for 90s

        Args:
            prompt[str]: The prompt string to wait for
            timeout[int]: How long to wait in secs
        Returns:
            the output data or 'timeout'
        """
        if prompt is None:
            prompt = self.prompt
        data = []
        while True:
            try:
                output = await asyncio.wait_for(
                    self._stdout.readuntil(prompt), timeout=timeout)
                data.append(output)
                return ''.join(data)
            except asyncio.IncompleteReadError as exc:
                if exc.partial:
                    data.append(exc.partial)
                    self.logger.warning('Received partial data, continuing')
                else:
                    continue
            except asyncio.TimeoutError:
                self.current_exception = asyncio.TimeoutError
                self.logger.error(f'{self.address}.{self.port} '
                                  'Timed out waiting for expected prompt')
                # Return something that won't ever be in real output
                await self._close_connection()
                self.prompt = self.IOS_DEFAULT_PROMPT
                return 'suzieq timeout'

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:
        '''Parse the version for uptime and hostname'''
        if not isinstance(output, list):
            # In some errors, the output returned is not a list
            self.bootupTimestamp = -1
            return

        if output[0]["status"] == 0:
            data = output[0]['data']
            hostupstr = re.search(r'(\S+)\s+uptime is (.*)\n', data)
            if hostupstr:
                self._set_hostname(hostupstr.group(1))
                self.prompt = tuple(f'{self.hostname}{x}'
                                    for x in self.IOS_DEFAULT_PROMPT)

                timestr = hostupstr.group(2)
                self.bootupTimestamp = parse_relative_timestamp(
                    timestr, output[0]['cmd_timestamp'] / 1000)
            else:
                self.logger.error(
                    f'Cannot parse uptime from {self.address}:{self.port}')
                self.bootupTimestamp = -1

            self._extract_nos_version(data)

    async def _ssh_gather(self, service_callback, cmd_list, cb_token, oformat,
                          timeout, reconnect, only_one=False):
        """Run ssh for cmd in cmdlist and place output on service callback
           This is different from IOSXE to avoid reinit node info each time
        """

        result = []
        if cmd_list is None:
            await self._post_result(service_callback, result, cb_token)
            return

        self.logger.info(
            f'{self.hostname} {self.address}:{self.port} '
            f'executing cmds: {cmd_list}'
        )

        # The device may have closed the interactive session while idle
        # (exec-timeout shorter than the poll period). Writing to it would
        # fail with 'Channel not open for sending', so reconnect first.
        if self._stdin is not None and self._stdin.is_closing():
            self.logger.warning(
                '%s: interactive session closed by device, reconnecting',
                self.hostname)
            await self._close_connection()

        if not self.is_connected or not self._stdin:
            if reconnect:
                await self._init_ssh()
            else:
                logger.debug(f'{self.address}:{self.port} is connecting, '
                             'avoid a nested connection attempt.')

        if not self._conn or not self._stdin:
            for cmd in cmd_list:
                self.logger.error(
                    "Unable to connect to node %s (%s) cmd %s",
                    self.address, self.hostname, cmd)
                result.append(self._create_error(cmd))
            await self._post_result(service_callback, result, cb_token)
            return

        timeout = timeout or self.cmd_timeout
        async with self._cmd_pacer.wait(self.per_cmd_auth):
            for cmd in cmd_list:
                try:
                    if self.slow_host:
                        await asyncio.sleep(self.SLEEP_BET_CMDS_SLOW)

                    cmd_timestamp = time.time()
                    self._stdin.write(cmd + '\n')
                    output = await self.wait_for_prompt(timeout=timeout)
                    if 'Invalid input detected' in output:
                        status = -1
                    elif 'suzieq timeout' in output:
                        status = HTTPStatus.REQUEST_TIMEOUT
                    else:
                        status = 0
                        # Strip out the command prompt that gets added
                        if output[-2:].strip() in ["#", "$"]:
                            output = output[:-2]
                    result.append(self._create_result(
                        cmd, status, output, cmd_timestamp))
                    continue
                except Exception as e:
                    self.current_exception = e
                    result.append(self._create_error(cmd))
                    if not isinstance(e, asyncio.TimeoutError):
                        self.logger.error(
                            f'{self.hostname} {self.address}:{self.port}'
                            f'output failed for {cmd} due to {e}')
                        try:
                            await self._close_connection()
                            self.logger.debug("Closed conn successfully for "
                                              f"{self.hostname}")
                        except Exception as close_exc:
                            self.logger.error(
                                f"Caught an exception closing {self.hostname}"
                                f" for {cmd}: {close_exc}")
                    else:
                        self.logger.error(
                            f'{self.hostname} {self.address}:{self.port}'
                            f'output failed for {cmd} due to timeout')
                    break

        await self._post_result(service_callback, result, cb_token)

    def _extract_nos_version(self, data: str) -> None:
        match = re.search(r', Version\s+([^ ,]+)', data)
        if match:
            self.version = match.group(1).strip()
        else:
            self.logger.warning(
                f'Cannot parse version from {self.address}:{self.port}')
            self.version = "all"


class IOSNode(IosXENode):
    '''Classic IOS Node-specific implementation'''

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')


class JunosNode(Node):
    '''Juniper's Junos node-specific implementation'''

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        """Fill in the boot time of the node by running requisite cmd"""
        if self.devtype == 'junos-evo':
            cmdlist = ["show system uptime|display json",
                       'show version node all']
        else:
            cmdlist = ["show system uptime|display json",
                       'show version']
        await self._exec_cmd(self._parse_init_dev_data, cmdlist, None,
                             "mixed", reconnect=reconnect)

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:
        """Parse the uptime command output"""
        if output[0]["status"] == 0:
            data = output[0]["data"]
            try:
                jdata = json.loads(data.replace('\n', '').strip())

                if jdata.get('multi-routing-engine-results'):
                    jdata = (jdata['multi-routing-engine-results'][0]
                             ['multi-routing-engine-item'][0])

                timestr = (jdata['system-uptime-information'][0]
                           ['system-booted-time'][0]['date-time'][0]
                           ['attributes'])

            except Exception:
                self.logger.warning(
                    f'{self.address}:{self.port} Unable to parse junos boot '
                    f'time from {data}')
                timestr = '{"junos:seconds": "0"}'

            self.bootupTimestamp = get_timestamp_from_junos_time(
                timestr, ms=False)

        if (len(output) > 1) and (output[1]["status"] == 0):
            data = output[1]["data"]
            hmatch = re.search(r'\bHostname:\s+(\S+)\b', data)
            if hmatch:
                # TODO
                # In case of a VC, we'll need to strip off some chars
                # at the end such as -re0 or -re1. Lets do this with a
                # separate option passed via the inventory device setting.
                self._set_hostname(hmatch.group(1))

            self._extract_nos_version(data)

    def _extract_nos_version(self, data) -> None:
        """Extract the version from the output of show version"""
        match = re.search(r'Junos: (\S+)', data)
        if match:
            self.version = match.group(1).strip()
        else:
            self.logger.warning(
                f'Cannot parse version from {self.address}:{self.port}')
            self.version = "all"


class NxosNode(Node):
    '''Cisco's NXOS Node-specific implementation'''

    async def _exec_service(self, service_callback, svc_defn: dict,
                            cb_token: RsltToken):
        # Local fix: with devtype supplied, services are dispatched before
        # the init `show version` has set self.version. LegacyVersion("all")
        # < "9.3(0)" is True, so the first cycle sends the plain-text
        # commands (show version, show bgp ..., show ip arp ...) to NX-OS
        # >= 9.3 and the JSON parse fails. Connect and init the device data
        # first; concurrent callers wait on the connection lock.
        if self.version == "all" and self.transport == "ssh":
            try:
                await self._init_ssh()
            except Exception as e:
                self.logger.error('%s: init before %s failed: %s',
                                  self.address, cb_token.service, e)
        await super()._exec_service(service_callback, svc_defn, cb_token)

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        '''Gather data for service via device REST API'''
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        """Fill in the boot time of the node by running requisite cmd"""
        await self._exec_cmd(self._parse_init_dev_data,
                             ["show version", "show hostname"], None,
                             'mixed', reconnect=reconnect)

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:
        """Parse the uptime command output"""

        hostname = ''

        if output[0]["status"] == 0:
            data = output[0]["data"]

            self._extract_nos_version(data)
            uptime_grp = re.search(r'Kernel\s+uptime\s+is\s+([^\n]+)', data)
            if uptime_grp:
                self.bootupTimestamp = parse_relative_timestamp(
                    uptime_grp.group(1), output[0]['cmd_timestamp'] / 1000)

        if len(output) > 1:
            if output[1]["status"] == 0:
                hostname = output[1]["data"].strip()
        else:
            if output[0]['hostname'] != output[0]['address']:
                hostname = output[0]['hostname']

        if hostname:
            self._set_hostname(hostname)

    def _extract_nos_version(self, data: str) -> None:

        version = ''
        vgrp = re.search(r'system:\s+version\s+([^\n]+)', data)
        if vgrp:
            version = vgrp.group(1)
        else:
            vgrp = re.search(r'NXOS:\s+version\s+(\S+)', data)
            if vgrp:
                version = vgrp.group(1)
        if not version:
            self.logger.warning(
                f'Cannot parse version from {self.address}:{self.port}')
            self.version = "all"
        else:
            self.version = version


class SonicNode(Node):
    '''SONiC Node-specific implementtaion'''

    async def _rest_connect(self):
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        '''Gather data for service via device REST API'''
        raise NotImplementedError(
            f'{self.address}: REST transport is not supported')

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        """Fill in the boot time of the node by running requisite cmd"""
        await self._exec_cmd(self._parse_init_dev_data,
                             ["cat /proc/stat | grep btime | grep -o '[0-9]*'",
                              "hostname", "show version"],
                             None, 'text', reconnect=reconnect)

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:
        """Parse the uptime command output"""

        if output[0]["status"] == 0:
            self.bootupTimestamp = int(output[0]["data"])
        if (len(output) > 1) and (output[1]["status"] == 0):
            self.hostname = output[1]["data"].strip()
        if (len(output) > 2) and (output[2]["status"] == 0):
            self._extract_nos_version(output[2]["data"])

    def _extract_nos_version(self, data: str) -> None:
        match = re.search(r'Version:\s+SONiC-OS-([^-]+)', data)
        if match:
            self.version = match.group(1).strip()
        else:
            self.logger.warning(
                f'Cannot parse version from {self.address}:{self.port}')
            self.version = "all"


class PanosNode(Node):
    '''Node object representing access to a Palo Alto Networks FW'''

    async def _fetch_init_dev_data_devtype(self, _reconnect: bool):
        discovery_cmd = 'show system info'
        result = []
        try:
            # temporary hack to detect device info using ssh
            async with self._cmd_pacer.wait():
                async with asyncssh.connect(
                        self.address, port=22, username=self.username,
                        password=self.password, known_hosts=None) as conn:
                    async with conn.create_process() as process:
                        cmd_timestamp = time.time()
                        process.stdin.write(f'{discovery_cmd}\n')
                        output = ""
                        output += await process.stdout.read(1)
                        try:
                            await asyncio.wait_for(
                                process.wait_closed(), timeout=0.1)
                        except asyncio.TimeoutError:
                            pass

                        stdout, _ = process.collect_output()
                        output += stdout
                        result = [self._create_result(discovery_cmd, 0, output,
                                                      cmd_timestamp)]
        except Exception as e:
            self.current_exception = e
            result.append(self._create_error(discovery_cmd))
            if isinstance(e, asyncssh.misc.PermissionDenied):
                self.logger.error(
                    f'{self.address}:{self.port}: permission denied')
                self._retry -= 1
            else:
                self.logger.error(
                    f'{self.hostname}:{self.port}: Command "{discovery_cmd}" '
                    f'failed due to {e}')
        await self._parse_init_dev_data(result, None)

    async def get_api_key(self):
        """Authenticate to get the api key needed in all cmd requests"""
        url = f"https://{self.address}:{self.port}/api/?type=keygen&user=" \
            f"{self.username}&password={self.password}"

        if not self._retry:
            return
        async with self._cmd_pacer.wait(self.per_cmd_auth):
            timeout = aiohttp.ClientTimeout(self.connect_timeout)
            async with self._conn.get(url, timeout=timeout) as response:
                status, xml = response.status, await response.text()
                if status == 200:
                    data = xmltodict.parse(xml)
                    self.api_key = data["response"]["result"]["key"]
                    # reset retry count, just in case.
                    self._retry = self._max_retries_on_auth_fail
                elif status == 403:
                    self.logger.error('Invalid credentials, could not get api '
                                      f'key for {self.address}:{self.port}.')
                    self._retry -= 1
                else:
                    self.logger.error('Unknown error, could not get '
                                      'api key for '
                                      f'{self.address}:{self.port}.')

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:
        """Parse the uptime command output"""
        if output[0]["status"] == 0:
            data = output[0]["data"]
            # extract uptime
            match = re.search(
                r'uptime:\s+(\d+)\sdays,\s(\d+):(\d+):(\d+)', data)

            if match:
                days = match.group(1).strip()
                hours = match.group(2).strip()
                minutes = match.group(3).strip()
                seconds = match.group(4).strip()
                upsecs = 86400 * int(days) + 3600 * int(hours) + \
                    60 * int(minutes) + int(seconds)
                self.bootupTimestamp = int(
                    (output[0]['cmd_timestamp'] / 1000) - float(upsecs))
            else:
                self.logger.warning(
                    f'Cannot parse uptime from {self.address}:{self.port}')

            # extract hostname
            hmatch = re.search(r'hostname:\s+(\S+)\n', data)
            if hmatch:
                self.hostname = hmatch.group(1).strip()
            else:
                self.logger.warning(
                    f'Cannot parse hostname from {self.address}:{self.port}')

            self._extract_nos_version(data)

    def _extract_nos_version(self, data: str) -> None:
        vmatch = re.search(r'sw-version:\s+(\S+)', data)
        if vmatch:
            self.version = vmatch.group(1).strip()
        else:
            self.logger.warning(
                f'Cannot parse version from {self.address}:{self.port}')
            self.version = "all"

    async def _rest_connect(self):
        # In case of PANOS, getting here means REST is up
        if not self._conn:
            async with self._cmd_pacer.wait(self.per_cmd_auth):
                timeout = aiohttp.ClientTimeout(self.connect_timeout)
                try:
                    self._conn = aiohttp.ClientSession(
                        conn_timeout=timeout,
                        connector=aiohttp.TCPConnector(ssl=False),
                    )
                    if self.api_key is None:
                        await self.get_api_key()
                    # If the api_key is still None we can't gather any data.
                    # Ensure that the connection pool is closed and set it to
                    # None so that _rest_gather can fail gracefully.
                    if self.api_key is None:
                        await self._close_connection()
                except Exception as e:
                    await self._close_connection()
                    self.logger.error(
                        f'{self.transport}://{self.hostname}:{self.port}, '
                        f'Unable to communicate due to error: {str(e)}')

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):

        result = []
        if not cmd_list:
            return result

        timeout = aiohttp.ClientTimeout(timeout or self.connect_timeout)

        url = f"https://{self.address}:{self.port}/api/"

        status = 200  # status OK

        if not self.is_connected or self._is_connecting:
            if reconnect:
                await self._init_rest()
            if not self.is_connected:
                self.logger.error(
                    f'Unable to connect to node {self.address}:{self.port}'
                    f'. While executing: {cmd_list}')
                for cmd in cmd_list:
                    result.append(self._create_error(cmd))
                await self._post_result(service_callback, result, cb_token)
                return

        async with self._cmd_pacer.wait(self.per_cmd_auth):
            try:
                for cmd in cmd_list:
                    self.logger.info(f'{self.address}:{self.port} exec: {cmd}')
                    url_cmd = f"{url}?type=op&cmd={cmd}&key={self.api_key}"
                    cmd_timestamp = time.time()
                    async with self._conn.get(
                            url_cmd, timeout=timeout) as response:
                        status, xml = response.status, await response.text()
                        if status == 200:
                            json_out = json.dumps(
                                xmltodict.parse(xml))
                            result.append(
                                self._create_result(
                                    cmd, status, json_out, cmd_timestamp)
                            )
                        else:
                            result.append(self._create_error(cmd))
                            self.logger.error(
                                f'{self.transport}://{self.hostname}:'
                                f'{self.port}: Command {cmd} failed with '
                                f'status {response.status}')
            except Exception as e:
                self.current_exception = e
                for cmd in cmd_list:
                    result.append(self._create_error(cmd))
                self.logger.error(
                    f"{self.transport}://{self.hostname}:{self.port} "
                    f"Unable to communicate due to {str(e)}")

        await self._post_result(service_callback, result, cb_token)


class RouterosNode(Node):
    '''Node object representing access to a MikroTik RouterOS v7 device.

    Data is gathered via the RouterOS REST API (/rest/<menu path>), served
    by the www-ssl (https) or www (http) IP service. Each "command" in the
    service config is a REST menu path, optionally with a query string,
    e.g. "ip/route" or "interface?.proplist=name,type".

    "monitor:<menu path>" runs the menu's read-only monitor action once on
    all its enabled entries (see _rest_monitor), for state RouterOS reports
    only there, such as ethernet link rate and SFP module data.
    '''

    # RouterOS CLI commands run over SSH on the standard port: the inventory
    # has no separate SSH port for REST (http/https) devices.
    SSH_PORT = 22

    # Menus that answer HTTP 500 (no detail) on hardware lacking the feature,
    # e.g. bridge MLAG on RB3011. Kept to an explicit list so that any other
    # 500 still surfaces as a failure.
    _EMPTY_ON_500 = ('interface/bridge/mlag',)

    MONITOR_PREFIX = 'monitor:'

    async def _rest_connect(self):
        if self._conn:
            return
        async with self._cmd_pacer.wait(self.per_cmd_auth):
            timeout = aiohttp.ClientTimeout(total=self.connect_timeout)
            self._conn = aiohttp.ClientSession(
                auth=aiohttp.BasicAuth(self.username, self.password),
                timeout=timeout,
                # RouterOS ships self-signed certs by default
                connector=aiohttp.TCPConnector(ssl=False),
            )

    async def _fetch_init_dev_data_devtype(self, reconnect: bool):
        await self._rest_gather(self._parse_init_dev_data,
                                ['system/resource', 'system/identity'],
                                None, reconnect=reconnect)

    async def _parse_init_dev_data_devtype(self, output, cb_token) -> None:
        resource = json.loads(output[0]['data'])
        identity = json.loads(output[1]['data'])

        upsecs = parse_routeros_duration(resource['uptime'])
        self.bootupTimestamp = int(
            output[0]['cmd_timestamp'] / 1000 - upsecs)
        self.hostname = identity['name']
        self._extract_nos_version(resource['version'])

    def _extract_nos_version(self, data: str) -> None:
        # "7.20 (stable)", "7.21beta2 (testing)"
        vmatch = re.match(r'\s*(\d+\.\d+(?:\.\d+)?)', data)
        if vmatch:
            self.version = vmatch.group(1)
        else:
            self.logger.warning(
                f'Cannot parse version from {self.address}:{self.port}: '
                f'{data}')
            self.version = "all"

    async def _rest_gather(self, service_callback, cmd_list, cb_token,
                           oformat="json", timeout=None, reconnect=True):
        """Run the commands and post the results.

        A command starting with "/" is a RouterOS CLI command (e.g.
        "/export terse") which REST cannot serve; it is run over SSH.
        Anything else is a REST menu path. Results keep the order of
        cmd_list.
        """
        result = []
        if not cmd_list:
            return result

        rest_cmds = [c for c in cmd_list if not self._is_cli_cmd(c)]
        cli_cmds = [c for c in cmd_list if self._is_cli_cmd(c)]
        rest_res = iter(await self._rest_run(rest_cmds, timeout, reconnect)
                        if rest_cmds else [])
        cli_res = iter(await self._cli_run(cli_cmds, timeout)
                       if cli_cmds else [])
        for cmd in cmd_list:
            result.append(next(cli_res if self._is_cli_cmd(cmd)
                               else rest_res))

        await self._post_result(service_callback, result, cb_token)
        return result

    @staticmethod
    def _is_missing_menu(body: str) -> bool:
        '''True if a RouterOS 400 reply says the menu path doesn't exist'''
        try:
            detail = json.loads(body).get('detail', '')
        except (json.JSONDecodeError, AttributeError):
            return False
        return detail.startswith(('no such command prefix',
                                  'no such command or directory'))

    @staticmethod
    def _is_cli_cmd(cmd: str) -> bool:
        return isinstance(cmd, str) and cmd.startswith('/')

    async def _cli_run(self, cmd_list, timeout=None) -> list:
        """Run RouterOS CLI commands over a short-lived SSH connection.

        Used for data REST cannot provide (e.g. /export). The connection is
        opened per call and closed afterwards: such commands run rarely.
        """
        result = []
        run_timeout = timeout or self.cmd_timeout
        options = self._init_ssh_options()
        conn = None
        try:
            async with self._cmd_pacer.wait(self.per_cmd_auth):
                if self.jump_host and not self._tunnel:
                    await self._init_jump_host_connection(options)
                    if not self._tunnel:
                        raise ConnectionError('jump host not reachable')
                if self._tunnel:
                    conn = await self._tunnel.connect_ssh(
                        self.address, port=self.SSH_PORT,
                        username=self.username, options=options)
                else:
                    conn = await asyncssh.connect(
                        self.address, port=self.SSH_PORT,
                        username=self.username, options=options)
            for cmd in cmd_list:
                self.logger.info(f'{self.address}:{self.SSH_PORT} ssh '
                                 f'exec: {cmd}')
                cmd_timestamp = time.time()
                try:
                    proc = await conn.run(cmd, timeout=run_timeout)
                except (asyncssh.Error, OSError, asyncio.TimeoutError) as e:
                    self.current_exception = e
                    self.logger.error(
                        f'{self.address}:{self.SSH_PORT}: {cmd} failed: '
                        f'{type(e).__name__} {e}')
                    result.append(self._create_error(cmd))
                    continue
                if proc.exit_status == 0:
                    self.current_exception = None
                    result.append(self._create_result(
                        cmd, 0, str(proc.stdout), cmd_timestamp))
                else:
                    self.logger.error(
                        f'{self.address}:{self.SSH_PORT}: {cmd} exited '
                        f'with {proc.exit_status}')
                    status = (proc.exit_status
                              if proc.exit_status is not None else -1)
                    result.append(self._create_result(
                        cmd, status,
                        {'error': str(proc.stderr or proc.stdout)},
                        cmd_timestamp))
        except (asyncssh.Error, OSError, asyncio.TimeoutError) as e:
            self.current_exception = e
            self.logger.error(
                f'ssh://{self.address}:{self.SSH_PORT}: connection failed: '
                f'{type(e).__name__} {e}')
            if isinstance(e, asyncssh.HostKeyNotVerifiable):
                self.logger.error(
                    f'{self.address}: SSH host key is unknown (needed for '
                    'CLI-only data such as devconfig). If you do not need to '
                    'verify the host identity, add "ignore-known-hosts: '
                    'True" in the device section of the inventory')
            # Already collected results stay; the rest are errors
            for cmd in cmd_list[len(result):]:
                result.append(self._create_error(cmd))
        finally:
            if conn:
                conn.close()
                await conn.wait_closed()
        return result

    async def _rest_run(self, cmd_list, timeout=None, reconnect=True) -> list:
        result = []
        if not self.is_connected or self._is_connecting:
            if reconnect:
                await self._init_rest()
            if not self.is_connected:
                self.logger.error(
                    f'Unable to connect to node {self.address}:{self.port}'
                    f'. While executing: {cmd_list}')
                for cmd in cmd_list:
                    result.append(self._create_error(cmd))
                return result

        req_timeout = aiohttp.ClientTimeout(
            total=timeout or self.cmd_timeout)
        base_url = f'{self.transport}://{self.address}:{self.port}/rest'

        async with self._cmd_pacer.wait(self.per_cmd_auth):
            for cmd in cmd_list:
                self.logger.info(f'{self.address}:{self.port} exec: {cmd}')
                cmd_timestamp = time.time()
                try:
                    if cmd.startswith(self.MONITOR_PREFIX):
                        status, body = await self._rest_monitor(
                            base_url, cmd[len(self.MONITOR_PREFIX):],
                            req_timeout)
                    else:
                        status, body = await self._rest_get(
                            f'{base_url}/{cmd}', req_timeout)
                except (aiohttp.ClientError, asyncio.TimeoutError,
                        ValueError) as e:
                    self.current_exception = e
                    self.logger.error(
                        f'{self.transport}://{self.address}:{self.port}: '
                        f'{cmd} failed: {type(e).__name__} {e}')
                    result.append(self._create_error(cmd))
                    continue

                if status == 200:
                    self.current_exception = None
                    result.append(self._create_result(
                        cmd, status, body, cmd_timestamp))
                    continue

                if status == 400 and self._is_missing_menu(body):
                    # The menu doesn't exist on this model/version (e.g.
                    # system/routerboard on CHR): no data, not a failure
                    self.logger.debug(
                        f'{self.address}:{self.port}: {cmd} not present on '
                        'this device, treating as empty')
                    result.append(self._create_result(
                        cmd, 200, '[]', cmd_timestamp))
                    continue

                if (status == 500 and
                        cmd.split('?', 1)[0] in self._EMPTY_ON_500):
                    self.logger.debug(
                        f'{self.address}:{self.port}: {cmd} not supported '
                        'on this model, treating as empty')
                    result.append(self._create_result(
                        cmd, 200, '[]', cmd_timestamp))
                    continue

                if status == 401:
                    self.logger.error(
                        f'{self.address}:{self.port}: invalid credentials')
                    self._retry -= 1
                else:
                    # RouterOS returns {"error":..,"message":..,"detail":..}
                    self.logger.error(
                        f'{self.transport}://{self.address}:{self.port}: '
                        f'{cmd} failed with status {status}: {body[:200]}')
                result.append(self._create_result(
                    cmd, status, {'error': body}, cmd_timestamp))

        return result

    async def _rest_get(self, url: str, timeout) -> tuple:
        async with self._conn.get(url, timeout=timeout) as response:
            return response.status, await response.text()

    async def _rest_monitor(self, base_url: str, menu: str, timeout) -> tuple:
        """POST <menu>/monitor once for every enabled entry of the menu.

        The monitor action needs explicit entries ("numbers"): "[find]" or
        "all" are rejected, so the entries are listed first. Returns
        (status, body) of the failing request, or of the monitor call.
        """
        status, body = await self._rest_get(
            f'{base_url}/{menu}?.proplist=.id,disabled', timeout)
        if status != 200:
            return status, body
        ids = [e['.id'] for e in json.loads(body)
               if '.id' in e and not routeros_bool(e.get('disabled'))]
        if not ids:
            return status, '[]'
        async with self._conn.post(
                f'{base_url}/{menu}/monitor',
                json={'numbers': ','.join(ids), 'once': ''},
                timeout=timeout) as response:
            return response.status, await response.text()

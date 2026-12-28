import ast
import errno
import fcntl
import getpass
import json
import logging
import os
import platform
import re
import sys
from datetime import datetime
from importlib.util import find_spec
from ipaddress import ip_network
from itertools import groupby
from logging.handlers import RotatingFileHandler
from os import getenv
from time import time
from typing import Any, Dict, List, Literal, Optional, Set, Union, Tuple

import pandas as pd
import psutil
import pyarrow as pa
import yaml
from dateparser import parse
from dateutil.relativedelta import relativedelta
from pytz import all_timezones
from tzlocal import get_localzone

from suzieq.shared.exceptions import SensitiveLoadError
from suzieq.shared.schema import SchemaForTable
from suzieq.version import SUZIEQ_VERSION

logger = logging.getLogger(__name__)
MAX_MTU = 9216
# MISSING_SPEED: the interface doesn't provide a speed and I have to complain
# NO_SPEED: the interface doesn't provide a speed but I don't care
#           (for example virtual interfaces)
# MISSING_SPEED_IF_TYPES: list of interface-types that will have MISSING_SPEED
#                         if the speed is invalid.
#                         Types which are not in this list will have NO_SPEED
MISSING_SPEED = -1
NO_SPEED = 0
MISSING_SPEED_IF_TYPES = ['ethernet', 'bond', 'bond_slave']
SUPPORTED_ENGINES = ['pandas', 'rest']
DATA_FORMATS = ["text", "json", "csv", "markdown"]


PollerTransport = Literal['ssh', 'https']


def validate_sq_config(cfg):
    """Validate Suzieq config file

    Parameters:
    -----------
    cfg: yaml object, YAML encoding of the config file

    Returns:
    --------
    status: None if all is good or error string
    """

    if not isinstance(cfg, dict):
        return "FATAL: Invalid config file format"

    ddir = cfg.get("data-directory", None)
    if not ddir:
        return "FATAL: No data directory for output files specified"

    if not os.path.isdir(ddir):
        os.makedirs(ddir, exist_ok=True)

    if (not os.path.isdir(ddir) or not (os.access(ddir, os.R_OK | os.W_OK |
                                                  os.EX_OK))):
        if os.getenv('SQENV', None) == 'docker':
            return f'FATAL: Data directory {ddir} is not an accessible ' \
                'dir.\nIt looks like you are using docker, make sure that ' \
                'the mounted volume has the proper permissions.\nYou can ' \
                'update the permissions using the following command:\n\n' \
                'docker run --user root -v samples_parquet-db:/home/suzieq'\
                '/parquet --rm netenglabs/suzieq -c "chown -R ' \
                '1000:1000 parquet"'
        else:
            return f'FATAL: Data directory {ddir} is not an accessible dir'

    # Locate the service and schema directories
    svcdir = cfg.get('service-directory', None)
    if (not (svcdir and os.path.isdir(ddir) and
             os.access(svcdir, os.R_OK | os.W_OK | os.EX_OK))):
        sqdir = get_sq_install_dir()
        svcdir = f'{sqdir}/config'
        if os.access(svcdir, os.R_OK | os.EX_OK):
            cfg['service-directory'] = svcdir
        else:
            svcdir = None

    if not svcdir:
        return 'FATAL: No service directory found'

    schemadir = cfg.get('schema-directory', None)
    if not (schemadir and os.access(schemadir, os.R_OK | os.EX_OK)):
        schemadir = f'{svcdir}/schema'
        if os.access(schemadir, os.R_OK | os.EX_OK):
            cfg['schema-directory'] = schemadir
        else:
            schemadir = None

    if not schemadir:
        return 'FATAL: No schema directory found'

    # Move older format logging level and period to appropriate new location
    if 'poller' not in cfg:
        cfg['poller'] = {}

    for knob in ['logging-level', 'period']:
        if knob in cfg:
            cfg['poller'][knob] = cfg[knob]

    if 'rest' not in cfg:
        cfg['rest'] = {}

    for knob in ['API_KEY', 'rest_certfile', 'rest_keyfile']:
        if knob in cfg:
            cfg['rest'][knob] = cfg[knob]

    error = _load_rest_api_key(cfg)
    if error:
        return error

    # Verify timezone if present is valid
    def_tz = get_localzone().zone
    reader = cfg.get('analyzer', {})
    if reader and isinstance(reader, dict):
        usertz = reader.get('timezone', '')
        if usertz and usertz not in all_timezones:
            return f'Invalid timezone: {usertz}'
        elif not usertz:
            reader['timezone'] = def_tz
    else:
        cfg['analyzer'] = {'timezone': def_tz}

    return None


def _load_rest_api_key(cfg: Dict) -> str:
    """Loads the rest api key into the config

    Args:
        cfg (Dict): SuzieQ config

    Returns:
        str: Empty if the variable was loaded correctly,
        the error otherwise
    """
    if 'rest' in cfg and 'API_KEY' in cfg['rest']:
        api_key = cfg['rest']['API_KEY']
        if api_key == 'ask':
            # this function is called during the on_connect of the cli
            # Nubia doesn't allow the user to prompt anything at that point
            return "'ask' option is not available for REST API KEY"
        try:
            cfg['rest']['API_KEY'] = get_sensitive_data(api_key)
        except SensitiveLoadError as e:
            return f'Cannot load REST API KEY: {e}'
    return ''


def yaml_error_location(err: Exception) -> str:
    """Describe where a YAML error occurred, without echoing file content.

    The text of a yaml.YAMLError embeds the offending line of the file, which
    can contain secrets (REST API key, device credentials). Never print or log
    str(err) for errors raised while parsing files that may hold secrets;
    use this instead.

    Args:
        err (Exception): the exception raised by the YAML parser

    Returns:
        str: ' (line N, column M)' or an empty string if unknown
    """
    mark = getattr(err, 'problem_mark', None)
    if mark is None:
        return ''
    return f' (line {mark.line + 1}, column {mark.column + 1})'


def safe_error_reason(err: Exception) -> str:
    """Short reason for a non-YAML error, without echoing file content.

    Common OSErrors show their strerror (e.g. 'Permission denied'); any
    other exception shows only its class name, since its text may embed the
    content of a file holding secrets.

    Args:
        err (Exception): the exception to describe

    Returns:
        str: the reason
    """
    return getattr(err, 'strerror', None) or type(err).__name__


def load_sq_config(validate=True, config_file=None):
    """Load (and validate) basic suzieq config"""

    # Order of looking up suzieq config:
    #   Current directory
    #   ${HOME}/.suzieq/

    cfgfile = None
    cfg = {}

    cfgfile = sq_get_config_file(config_file)

    if cfgfile:
        try:
            with open(cfgfile, "r") as f:
                cfg = yaml.safe_load(f.read())
        except yaml.YAMLError as e:
            print(f'ERROR: Invalid YAML in config file {cfgfile}'
                  f'{yaml_error_location(e)}')
            sys.exit(1)
        except Exception as e:  # pylint: disable=broad-except
            print(f'ERROR: Unable to open config file {cfgfile}: '
                  f'{safe_error_reason(e)}')
            sys.exit(1)

        if not cfg:
            print(f'ERROR: Empty config file {cfgfile}')
            sys.exit(1)

        if validate:
            error_str = validate_sq_config(cfg)
            if error_str:
                print(f'ERROR: Invalid config file: {cfgfile}')
                print(error_str)
                sys.exit(1)
        else:
            # also without validation, I need to load the REST API key and,
            # if necessary, raise an error
            error = _load_rest_api_key(cfg)
            if error:
                print(f'ERROR: Invalid config file: {cfgfile}')
                print(error)
                sys.exit(1)

    if not cfg:
        print("suzieq requires a configuration file either in "
              "./suzieq-cfg.yml or ~/.suzieq/suzieq-cfg.yml")
        sys.exit(1)

    return cfg


def get_sensitive_data(input_method: str, ask_message: str = '') -> str:
    """This function is used by the inventory to specify sensitive data

    The valid methods are:
        - 'plain:' (default): copy the content of input (can be omitted)
        - 'env:': get the information from an environment variable
        - 'ask': write the information on the stdin

    Args:
        input_method (str): string with info for the sensitive value
        ask_message (str): message to prompt for the 'ask' method

    Raises:
        EnvVarLoadError: environment variable not found

    Returns:
        str: sensitive data
    """
    if not input_method:
        return input_method
    sens_data = input_method
    if input_method.startswith('env:'):
        input_method = input_method.split('env:')[1].strip()
        sens_data = getenv(input_method, '')
        if not sens_data:
            raise SensitiveLoadError(
                f'No environment variable called '
                f"'{input_method}'")
    elif input_method.startswith('plain:'):
        sens_data = input_method.split("plain:")[1].strip()
    elif input_method.startswith('ask'):
        sens_data = getpass.getpass(ask_message)
    return sens_data


def sq_get_config_file(config_file):
    """Get the path to the suzieq config file"""
    default_path = '{home}/.suzieq/suzieq-cfg.yml'
    if config_file:
        cfgfile = config_file
    elif os.path.exists("./suzieq-cfg.yml"):
        cfgfile = "./suzieq-cfg.yml"
    elif (os.getenv('HOME')
            and os.path.exists(default_path.format(home=os.getenv('HOME')))):
        return default_path.format(home=os.getenv('HOME'))
    else:
        if not os.getenv('HOME'):
            logger.warning(
                'Unable to determine the HOME directory, is $HOME env var '
                'properly set?')
        return None
    return cfgfile


def get_latest_files(folder, start="", end="", view="latest") -> list:
    '''Get list of relevant parquet files from folder'''
    lsd = []

    if start:
        ssecs = pd.to_datetime(
            start, infer_datetime_format=True).timestamp() * 1000
    else:
        ssecs = 0

    if end:
        esecs = pd.to_datetime(
            end, infer_datetime_format=True).timestamp() * 1000
    else:
        esecs = 0

    ts_dirs = False
    pq_files = False

    for root, dirs, files in os.walk(folder):
        flst = None
        if dirs and dirs[0].startswith("timestamp") and not pq_files:
            flst = get_latest_ts_dirs(dirs, ssecs, esecs, view)
            ts_dirs = True
        elif files and not ts_dirs:
            flst = get_latest_pq_files(files, root, ssecs, esecs, view)
            pq_files = True

        if flst:
            lsd.append(os.path.join(root, flst[-1]))

    return lsd


def get_latest_ts_dirs(dirs, ssecs, esecs, view):
    '''Get latest timestamp directories in a folder'''
    newdirs = None

    if not ssecs and not esecs:
        dirs.sort(key=lambda x: int(x.split("=")[1]))
        newdirs = dirs
    elif ssecs and not esecs:
        newdirs = list(filter(lambda x: int(x.split("=")[1]) > ssecs, dirs))
        if not newdirs and view != "changes":
            # FInd the entry most adjacent to this one
            newdirs = list(filter(lambda x: int(
                x.split("=")[1]) < ssecs, dirs))
    elif esecs and not ssecs:
        newdirs = list(filter(lambda x: int(x.split("=")[1]) < esecs, dirs))
    else:
        newdirs = list(
            filter(
                lambda x: int(x.split("=")[1]) < esecs and int(
                    x.split("=")[1]) > ssecs,
                dirs,
            )
        )
        if not newdirs and view != "changes":
            # FInd the entry most adjacent to this one
            newdirs = list(filter(lambda x: int(
                x.split("=")[1]) < ssecs, dirs))

    return newdirs


def get_latest_pq_files(files, root, ssecs, esecs, view):
    '''Get the latest parquet files given a fileset/start & end times & view'''
    newfiles = None

    if not ssecs and not esecs:
        files.sort(key=lambda x: os.path.getctime("%s/%s" % (root, x)))
        newfiles = files
    elif ssecs and not esecs:
        newfiles = list(
            filter(lambda x: os.path.getctime(
                "%s/%s" % (root, x)) > ssecs, files)
        )
        if not newfiles and view != "changes":
            # FInd the entry most adjacent to this one
            newfiles = list(
                filter(
                    lambda x: os.path.getctime(
                        "{}/{}".format(root, x)) < ssecs, files
                )
            )
    elif esecs and not ssecs:
        newfiles = list(
            filter(lambda x: os.path.getctime(
                "%s/%s" % (root, x)) < esecs, files)
        )
    else:
        newfiles = list(
            filter(
                lambda x: os.path.getctime("%s/%s" % (root, x)) < esecs
                and os.path.getctime("%s/%s" % (root, x)) > ssecs,
                files,
            )
        )
        if not newfiles and view != "changes":
            # Find the entry most adjacent to this one
            newfiles = list(
                filter(lambda x: os.path.getctime(
                    "%s/%s" % (root, x)) < ssecs, files)
            )
    return newfiles


def calc_avg(oldval, newval):
    '''Calculate average of old and new'''

    if not oldval:
        return newval

    return float((oldval+newval)/2)


def parse_relative_timestamp(
        uptime: str, relative_to: Optional[int] = None,
        ms=False) -> Optional[int]:
    """Convert a string of relative time into a timestamp

    This takes dateparser parsable strings such as
    '10 weeks, 4 days, 3 hours 11 mins' or '1w4d' or '00h05m040s'
    and converts it into a timestamp.

    Args:
        uptime (str): _description_
        relative_to (int, optional): provide a custom base epoch timestamp, if
            not provided, the base timestamp is "now". Time in s or ms
            depending on the value of the `ms` argument.
        ms (bool, optional): whether the function assumes time in seconds or
            milliseconds. Default to False.

    Returns:
        int: The epoch timestamp of the base time minus the uptime. Returned
            time in ms or s depending if ms=True
    """
    # We do not use the RELATIVE_BASE option of dateparser due to a bug in the
    # library causing a memory leak:
    # https://github.com/scrapinghub/dateparser/issues/985

    settings = {'TIMEZONE': 'utc',
                'RETURN_AS_TIMEZONE_AWARE': True}
    conversion_value = 1000 if ms else 1

    parsed_uptime = parse(uptime, settings=settings)
    if not parsed_uptime:
        return None

    ts_offset = time() - (relative_to / conversion_value) if relative_to else 0

    return int((parsed_uptime.timestamp() - ts_offset) * conversion_value)


def get_timestamp_from_cisco_time(in_data: str, timestamp: int) -> int:
    """Get timestamp in ms from the Cisco-specific timestamp string
    Examples of Cisco timestamp str are P2DT14H45M16S, P1M17DT4H49M50S etc.

    Args:
        in_data (str): The Cisco uptime string
        timestamp (int): the base unix timestamp IS SECONDS from which
            subtracting the uptime.

    Returns:
        int: a unix timestamp in milliseconds
    """
    if in_data and not in_data.startswith('P'):
        # NX-OS down peers: '17w5d, retry in 00:00:01'; keep the duration
        in_data = in_data.split(',')[0].strip()
        in_data = in_data.replace('y', 'years')
        in_data = in_data.replace('w', 'weeks')
        in_data = in_data.replace('d', 'days')

        ts_offset = time() - timestamp
        other_time = parse(in_data)
        if other_time:
            return int((other_time.timestamp() - ts_offset) * 1000)
        else:
            logger.error(f'Unable to parse relative time string, {in_data}')
            return 0

    months = days = hours = mins = secs = 0

    if 'T' in in_data:
        day, timestr = in_data[1:].split('T')
    else:
        day = in_data[1:]
        timestr = ''

    if 'Y' in day:
        years, day = day.split('Y')
        months = int(years)*12

    if 'M' in day:
        mnt, day = day.split('M')
        months = months + int(mnt)
    if 'D' in day:
        days = int(day.split('D')[0])

    if 'H' in timestr:
        hours, timestr = timestr.split('H')
        hours = int(hours)
    if 'M' in timestr:
        mins, timestr = timestr.split('M')
        mins = int(mins)
    if 'S' in timestr:
        secs = timestr.split('S')[0]
        secs = int(secs)

    delta = relativedelta(months=months, days=days,
                          hours=hours, minutes=mins, seconds=secs)
    return int((datetime.fromtimestamp(timestamp)-delta).timestamp()*1000)


def get_timestamp_from_iosxe_time(in_data: str, timestamp: int) -> int:
    """Get timestamp in ms from the Cisco IOS/XE-specific timestamp string
    Examples of Cisco timestamp str are 1w4d, 1d10h, 01:20:35, 00:01:56.

    Args:
        in_data (str): The IOSXE uptime string
        timestamp (int): the base unix timestamp IS SECONDS from which
            subtracting the uptime.

    Returns:
        int: a unix timestamp in milliseconds
    """
    if not in_data:
        return 0

    if ':' in in_data:
        # There's time and so we need to convert it into h/m/s
        in_data = (in_data.replace(':', 'h', 1)
                          .replace(':', 'm', 1)
                   ) + 's'

    return parse_relative_timestamp(in_data, timestamp, False) or 0


def get_timestamp_from_junos_time(in_data: Union[str, Dict[str, str]],
                                  relative_to: Optional[int] = None,
                                  ms=True) -> int:
    """Get timestamp in ms from the Junos-specific timestamp string
    The expected input looks like: "attributes" : {"junos:seconds" : "0"}.
    We don't check for format because we're assuming the input would be blank
    if it wasn't the right format.

    Args:
        in_data (Tuple[Dict, str]): the time data received from the device,
            The input can either be a dictionary or a JSON string.
        relative_to (int, optional): Subtract the extracted seconds to the
            provided epoch timestamp.
            If None, the function returns the seconds without further
            processing (e.g. useful when we already have an epoch timestamp).
            Defaults to None.
        ms (int, optional) If the True the result is returned in milliseconds
            otherwise the result will be in seconds.

    Returns:
        int: enlapsed time or unix timestamp
    """

    if not in_data:
        # Happens for logical interfaces such as gr-0/0/0
        secs = 0
    else:
        try:
            if isinstance(in_data, str):
                data = json.loads(in_data)
            else:
                data = in_data
            secs = int(data.get('junos:seconds', 0))
        except Exception:  # pylint: disable=broad-except
            logger.warning(f'Unable to convert junos secs from {in_data}')
            secs = 0

    conversion_unit = 1000 if ms else 1

    if relative_to:
        delta = relativedelta(seconds=int(secs))
        secs = (datetime.fromtimestamp(relative_to) - delta).timestamp()

    return int(secs * conversion_unit)


def convert_macaddr_format_to_colon(macaddr: str) -> str:
    """Convert various macaddr forms to standard ':' format, lowecase

    One unexpected side-effect, it'll convert the given string to lowercase
    even if it doesn't match a macaddr.

    :param macaddr: str, the macaddr string to convert
    :returns: the converted macaddr string or all 0s string if arg not str
    :rtype: str

    """
    if isinstance(macaddr, str):
        macaddr = macaddr.lower()
        if re.match(r'[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}', macaddr):
            return (':'.join([f'{x[:2]}:{x[2:]}'
                              for x in macaddr.split('.')]))
        if re.match(r'[0-9a-f]{2}-[0-9a-f]{2}-[0-9a-f]{2}-'
                    r'[0-9a-f]{2}-[0-9a-f]{2}-[0-9a-f]{2}',
                    macaddr):
            return macaddr.replace('-', ':')
        if re.match(r'[0-9a-f]{4}:[0-9a-f]{4}:[0-9a-f]{4}', macaddr):
            return (':'.join([f'{x[:2]}:{x[2:]}'
                              for x in macaddr.split(':')]))
        if ':' not in macaddr and re.match(r'[0-9a-f]{12}', macaddr):
            newmac = ''
            for i in range(0, 12, 2):
                newmac += f'{macaddr[i:i+2]}:'
            newmac = newmac[:-1]  # remove the trailing ':'
            return newmac
        if re.match(r'[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}', macaddr):
            return (':'.join([f'{x[:2]}:{x[2:]}'
                              for x in macaddr.split('-')]))
        return macaddr

    return '00:00:00:00:00:00'


def validate_network(network: str) -> bool:
    """Validate network address

    Args:
        network: (str) the network id to validate

    Returns:
        bool: A boolean with the result of the validation

    """
    try:
        if isinstance(network, str) and '/' in network:
            ip_network(network)
            return True
        return False
    except ValueError:
        return False


def validate_macaddr(macaddr: str) -> bool:
    """Validate mac address

    Args:
        macaddr: (str) the macaddr string to validate

    Returns:
        bool: A boolean with the result of the validation

    """
    if isinstance(macaddr, str):
        macaddr = convert_macaddr_format_to_colon(macaddr)
        if re.fullmatch(r'([0-9a-f]{2}:){5}[0-9a-f]{2}', macaddr):
            return True

    return False


def convert_rangestring_to_list(rangestr: str) -> list:
    """Convert a range list such as '1, 2-5, 10, 12-20' to list
    """

    tmplst = []
    if not isinstance(rangestr, str):
        return tmplst

    try:
        for x in rangestr.split(','):
            x = x.strip().split('-')
            if x[0]:
                if len(x) == 2:
                    intrange = list(range(int(x[0]), int(x[1])+1))
                    tmplst.extend(intrange)
                else:
                    tmplst.append(int(x[0]))
    except Exception:  # pylint: disable=broad-except
        logger.error(f"Range string parsing failed for {rangestr}")
        return []
    return tmplst


def convert_numlist_to_ranges(numList: List[int]) -> str:
    """Convert a given list of numbers into a range string

    Args:
        numList (List[int]): unsorted/sorted list of integers

    Returns:
        str: Range string such as '1-5, 10, 12-20'
    """
    result = ''
    for _, b in groupby(enumerate(sorted(numList)),
                        lambda pair: pair[1] - pair[0]):
        b = list(b)
        if len(b) > 1:
            result += f'{b[0][1]}-{b[-1][1]}, '
        else:
            result += f'{b[0][1]}, '

    return result[:-2]


# pylint: disable=too-many-statements
def match_rows(df: pd.DataFrame, **eq) -> pd.DataFrame:
    """Return the rows of df where every column equals the given value

    Used in place of DataFrame.query() with interpolated f-strings: the
    values (namespace, vrf, addresses, hostnames) can come from users or
    from devices and must never be evaluated as code.
    """
    mask = pd.Series(True, index=df.index)
    for col, val in eq.items():
        mask &= df[col] == val
    return df[mask]


class TrustedQuery(str):
    """A pandas query string written by Suzieq itself, never by a user.

    DataFrame.query() evaluates its argument as Python code, so user-supplied
    query strings are rejected (GHSA-jg82-c63p-pc59). Internal code that needs
    to pass a constant filter through the query_str plumbing wraps it in this
    type. REST/CLI/GUI input is always a plain str and can never be one. Only
    ever wrap string literals, or the output of build_query_str(), which
    checks the structure of what it builds (see _validate_query_str). Never
    wrap anything else derived from input.
    """


_QUERY_CMP_OPS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)


def _validate_query_str(query_str: str, names: Set[str]) -> None:
    """Check that a query built by build_query_str() has only the shapes it
    is meant to build, so that nothing a user typed can run as code.

    The query is parsed and only these are accepted, joined by and/or:
        <name> <op> <string or number>     (op is == != < <= > >=)
        [~]<name>.str.fullmatch(<string>)
    where <name> is one of the field names being filtered. Anything else
    (calls, attributes, @, backticks, subscripts, lambdas, other names) is
    refused, even if pandas would accept it.

    Args:
        query_str (str): the query to check
        names (Set[str]): the field names the query may refer to

    Raises:
        ValueError: if the query is not made only of the allowed shapes
    """
    def _bad() -> ValueError:
        return ValueError(f'unexpected query built from filters: '
                          f'{query_str!r}')

    def _is_const(node) -> bool:
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            node = node.operand
            return (isinstance(node, ast.Constant) and
                    type(node.value) in (int, float))
        return (isinstance(node, ast.Constant) and
                type(node.value) in (str, int, float))

    def _is_name(node) -> bool:
        return isinstance(node, ast.Name) and node.id in names

    def _check(node) -> None:
        if isinstance(node, ast.BoolOp):
            if not isinstance(node.op, (ast.And, ast.Or)):
                raise _bad()
            for val in node.values:
                _check(val)
        elif isinstance(node, ast.Compare):
            if not (_is_name(node.left) and len(node.ops) == 1 and
                    isinstance(node.ops[0], _QUERY_CMP_OPS) and
                    len(node.comparators) == 1 and
                    _is_const(node.comparators[0])):
                raise _bad()
        elif (isinstance(node, ast.UnaryOp) and
              isinstance(node.op, ast.Invert)):
            if not isinstance(node.operand, ast.Call):
                raise _bad()
            _check(node.operand)
        elif isinstance(node, ast.Call):
            func = node.func
            if not (isinstance(func, ast.Attribute) and
                    func.attr == 'fullmatch' and
                    isinstance(func.value, ast.Attribute) and
                    func.value.attr == 'str' and
                    _is_name(func.value.value) and
                    len(node.args) == 1 and not node.keywords and
                    isinstance(node.args[0], ast.Constant) and
                    isinstance(node.args[0].value, str)):
                raise _bad()
        else:
            raise _bad()

    try:
        tree = ast.parse(query_str, mode='eval')
    except (SyntaxError, ValueError):
        raise _bad() from None
    _check(tree.body)


def build_query_str(skip_fields: List, schema: SchemaForTable,
                    ignore_regex=True, **kwargs) -> TrustedQuery:
    """Build a pandas query starting from the given key/val pairs.

    The query is checked before it's returned (see _validate_query_str), so
    the result is a TrustedQuery: it can only compare the given fields with
    constants.

    Args:
        skip_fields (List): the fields we don't want to include in the query
        schema (SchemaForTable): the schema of the table where to apply the
            query.
        ignore_regex (bool, optional): Ignore all the fields containing a
            regex among the filters. Defaults to True.
    """
    def _clean_number(field: str, val: Any) -> str:
        """Return val as a plain number string, or raise ValueError.

        The result is interpolated into a string that pandas evaluates as
        a Python expression, so nothing but a number may get through.
        """
        if isinstance(val, bool):
            raise ValueError(f'invalid numeric filter for {field}: {val!r}')
        if isinstance(val, (int, float)):
            return str(val)
        if isinstance(val, str) and re.fullmatch(r'-?\d+(\.\d+)?',
                                                 val.strip()):
            return val.strip()
        raise ValueError(f'invalid numeric filter for {field}: {val!r}')

    def _build_number_filter(field: str, fval: Any):
        op = '=='
        val = fval
        if isinstance(fval, str):
            if fval.startswith(('<=', '>=')):
                val = fval[2:]
                op = fval[:2]
            elif fval.startswith(('<', '>')):
                val = fval[1:]
                op = fval[:1]
        return f'{field} {op} {_clean_number(field, val)}'

    def _escape(val: str) -> str:
        # Backslashes must be escaped first, otherwise a value ending in a
        # backslash escapes the closing quote of the string literal.
        return val.replace('\\', '\\\\').replace('"', '\\"')

    num_types = ['long', 'float', 'int']
    str_query = '{}{}.str.fullmatch("{}")'
    all_filters = []

    if not kwargs:
        return TrustedQuery('')

    for field, filter_vals in kwargs.items():
        match_filters = []
        not_filters = []
        # Check the skip conditions before proceeding
        if not filter_vals or field in skip_fields or field in ['groupby']:
            continue

        # Get info about the field if the field does not belong to the schema
        # ignore it
        field_info = schema.field(field)
        if not field_info:
            logger.warning(f'The field {field} does not belong to the schema')
            continue

        ftype = field_info.get('type', 'string')

        # In order to reduce the number of if/else transform a single filter
        # in a list to iterate over it
        if not isinstance(filter_vals, list):
            filter_vals = [filter_vals]

        # Apply a number filter
        if ftype in num_types:
            i = 0
            while i < len(filter_vals):
                fval = filter_vals[i]
                if isinstance(fval, str) and fval.startswith('!'):
                    not_filters.append(
                        f'{field} != {_clean_number(field, fval[1:])}')
                elif (isinstance(fval, str) and fval.startswith('>')
                        and i+1 < len(filter_vals)
                        and isinstance(filter_vals[i+1], str)
                        and filter_vals[i+1].startswith('<')):
                    # In this case we are checking if the user asked for an
                    # an interval. So if we find a sequence of > and <,
                    # we will combine the rules
                    start_rule = _build_number_filter(field, fval)
                    end_rule = _build_number_filter(field, filter_vals[i+1])
                    match_filters.append(f'({start_rule} and {end_rule})')
                    # Increment one more time, in order to skip the
                    # rule we already considered
                    i += 1
                else:
                    match_filters.append(_build_number_filter(field, fval))
                i += 1
        else:
            # Check if there are regex and in this case skip this field
            if ignore_regex and any(f for f in filter_vals
                                    if isinstance(f, str)
                                    and f.startswith(('~', '!~'))):
                continue

            for fval in filter_vals:
                val_to_use = fval
                use_not = False
                regex = False
                # As we are building a query string to provide to pandas we
                # need to escape the quotes in the provided values.
                if isinstance(fval, str):
                    if fval.startswith('!~'):
                        val_to_use = _escape(fval[2:])
                        use_not = True
                        regex = True
                    elif fval.startswith('~'):
                        val_to_use = _escape(fval[1:])
                        regex = True
                    elif fval.startswith('!'):
                        val_to_use = _escape(fval[1:])
                        use_not = True
                    else:
                        val_to_use = _escape(fval)

                if use_not:
                    if regex:
                        not_filters.append(
                            str_query.format('~', field, val_to_use))
                    else:
                        not_filters.append(f'{field} != "{val_to_use}"')
                else:
                    if regex:
                        match_filters.append(
                            str_query.format('', field, val_to_use))
                    else:
                        match_filters.append(f'{field} == "{val_to_use}"')

        match_str = ' or '.join(match_filters)
        not_str = ' and '.join(not_filters)
        field_filter = None

        if match_str and not_str:
            field_filter = f'({match_str}) and ({not_str})'
        elif match_str:
            field_filter = match_str
        elif not_str:
            field_filter = not_str

        if field_filter:
            all_filters.append(f'({field_filter})')

    query = ' and '.join(all_filters)
    if query:
        names = {f for f in kwargs if f not in skip_fields and
                 schema.field(f)}
        _validate_query_str(query, names)
    return TrustedQuery(query)


def poller_log_params(cfg: dict, is_controller=False, worker_id=0) -> tuple:
    """Get the log file, level and size for the given program from config
    It gets the base file name of the configuration file and appends a prefix
    which depends on the component of the poller

    Args:
        cfg (dict): The config dictionary
        is_controller (bool, optional): If the component is the controller.
            Defaults to False.
        worker_id (int, optional): The poller worker id. Defaults to 0.

    Returns:
        tuple: [description]
    """
    def_logfile = '/tmp/sq-poller.log'
    logfile, loglevel, logsize, log_stdout = get_log_params(
        'poller', cfg, def_logfile)
    file_name = logfile.split('.log')[0]
    if is_controller:
        file_name += '-controller.log'
    else:
        file_name += f'-{worker_id}.log'
    return file_name, loglevel, logsize, log_stdout


def get_log_params(prog: str, cfg: dict, def_logfile: str) -> tuple:
    """Get the log file, level and size for the given program from config

    The logfile is supposed to be defined by a variable called logfile
    within the hierarchy of the config dictionary. Thus, the poller log file
    will be {'poller': {'logfile': '/tmp/sq-poller.log'}}, for example.

    :param prog: str, The name of the program. Valid values are poller,
                      coaelscer, and rest.
    :param cfg: dict, The config dictionary
    :param def_logfile: str, The default log file to return
    :returns: log file name, log level, log size, and
              True/False for logging to stdout
    :rtype: str, str and int

    """
    if cfg:
        logfile = cfg.get(prog, {}).get('logfile', def_logfile)
        loglevel = cfg.get(prog, {}).get('logging-level', 'WARNING')
        logsize = cfg.get(prog, {}).get('logsize', 10000000)
        log_stdout = cfg.get(prog, {}).get('log-stdout', False)
    else:
        logfile = def_logfile
        loglevel = 'WARNING'
        logsize = 10000000
        log_stdout = False

    return logfile, loglevel, logsize, log_stdout


def init_logger(logname: str,
                logfile: str,
                loglevel: str = 'WARNING',
                logsize: int = 10000000,
                use_stdout: bool = False) -> logging.Logger:
    """Initialize the logger

    :param logname: str, the name of the app that's logging
    :param logfile: str, the log file to use
    :param loglevel: str, the default log level to set the logger to
    :param use_stdout: str, log to stdout instead of or in addition to file

    """

    fh = sh = None
    # this needs to be suzieq.poller, so that it is the root of all the
    # other pollers
    log = logging.getLogger(logname)
    log.setLevel(loglevel.upper())
    if logfile:
        fh = RotatingFileHandler(logfile, maxBytes=logsize, backupCount=2)
    if use_stdout:
        sh = logging.StreamHandler(sys.stdout)

    formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    if fh:
        fh.setFormatter(formatter)
    if sh:
        sh.setFormatter(formatter)

    # set root logger level, so that we set asyncssh log level
    #  asynchssh sets it's level to the root level
    root = logging.getLogger()
    root.setLevel(loglevel.upper())
    if fh:
        root.addHandler(fh)
    if sh:
        root.addHandler(sh)

    log.warning(f"log level {logging.getLevelName(log.level)}")

    return log


def known_devtypes() -> list:
    """Returns the list of known dev types"""
    return (['cumulus', 'eos', 'iosxe', 'iosxr', 'ios', 'junos-mx',
             'junos-qfx', 'junos-qfx10k', 'junos-ex', 'junos-es', 'junos-evo',
             'linux', 'nxos', 'sonic', 'panos'])


def humanize_timestamp(field: pd.Series, tz=None) -> pd.Series:
    '''Convert the UTC timestamp in Dataframe to local time.
    Use of pd.to_datetime will not work as it converts the timestamp
    to UTC. If the timestamp is already in UTC format, we get busted time.
    '''
    if field.empty:
        return field

    if pd.core.dtypes.common.is_datetime_or_timedelta_dtype(field):
        return field
    if pd.core.dtypes.common.is_datetime64_any_dtype(field):
        return field
    tz = tz or get_localzone().zone
    return field.apply(lambda x: datetime.utcfromtimestamp((int(x)/1000))) \
                .dt.tz_localize('UTC').dt.tz_convert(tz)


def expand_nxos_ifname(ifname: str) -> str:
    '''Expand shortned ifnames in NXOS to their full values, if required'''
    if not ifname:
        return ''
    if ifname.startswith('Eth') and 'Ether' not in ifname:
        return ifname.replace('Eth', 'Ethernet')
    elif ifname.startswith('Po') and 'port' not in ifname:
        return ifname.replace('Po', 'port-channel')
    elif ifname.startswith('Lo') and 'loop' not in ifname:
        return ifname.replace('Lo', 'loopback')
    return ifname


def expand_eos_ifname(ifname: str) -> str:
    '''Expand shortned ifnames in EOS to their full values, if required'''
    if not ifname:
        return ''
    if ifname.startswith("Eth") and 'Ether' not in ifname:
        return ifname.replace('Eth', 'Ethernet')
    if ifname.startswith("Et") and 'Ether' not in ifname:
        return ifname.replace('Et', 'Ethernet')
    elif ifname.startswith('Po') and 'Port' not in ifname:
        return ifname.replace('Po', 'Port-Channel')
    elif ifname.startswith('Vx') and 'Vxlan' not in ifname:
        return ifname.replace('Vx', 'Vxlan')
    elif ifname.startswith('Vl') and 'Vlan' not in ifname:
        return ifname.replace('Vl', 'Vlan')
    elif ifname.startswith('Ma') and 'Management' not in ifname:
        return ifname.replace('Ma', 'Management')
    return ifname


def ensure_single_instance(filename: str, block: bool = False) -> int:
    """Check there's only a single active instance of a process using lockfile

    It optionally can block waiting for the resource the become available.

    Use a pid file with advisory file locking to assure this.

    :returns: fd if lock was successful or 0
    :rtype: int

    """
    basedir = os.path.dirname(filename)
    if not os.path.exists(basedir):
        # Permission error or any other error will abort
        os.makedirs(basedir, exist_ok=True)

    fd = os.open(filename, os.O_RDWR | os.O_CREAT, 0o600)
    if fd:
        try:
            if block:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.truncate(fd, 0)
            os.write(fd, bytes(str(os.getpid()), 'utf-8'))
        except OSError:
            if OSError.errno == errno.EBUSY:
                # Return the PID of the process thats locked the file
                bpid = os.read(fd, 10)
                os.close(fd)
                try:
                    fd = -int(bpid)
                except ValueError:
                    fd = 0
            else:
                os.close(fd)
                fd = 0

    return fd


def expand_ios_ifname(ifname: str) -> str:
    """Get expanded interface name for IOSXR/XE given its short form

    :param ifname: str, short form of IOSXR interface name
    :returns: Expanded version of short form interface name
    :rtype: str
    """

    ifmap = {'Ap': 'AppGigabitEthernet',
             'BE': 'Bundle-Ether',
             'BV': 'BVI',
             'Eth': 'Ethernet',
             'Fas': 'FastEthernet',
             'Fa': 'FastEthernet',
             'Fi': 'FiftyGigE',
             'Fo': 'FortyGigE',
             'FH': 'FourHundredGigE',
             'Gi': 'GigabitEthernet',
             'Gig': 'GigabitEthernet',
             'Hu': 'HundredGigE',
             'Lo': 'Loopback',
             'Mg': 'MgmtEth',
             'Nu': 'Null',
             'Po': 'Port-channel',
             'TE': 'TenGigE',
             'Te': 'TenGigabitEthernet',
             'Ten': 'TenGigabitEthernet',
             'TF': 'TwentyFiveGigE',
             'TH': 'TwoHundredGigE',
             'Two': 'TwoGigabitEthernet',
             'Tw': 'TwoGigabitEthernet',
             'tsec': 'tunnel-ipsec',
             'tmte': 'tunnel-mte',
             'tt': 'tunnel-te',
             'tp': 'tunnel-tp',
             'Vl': 'Vlan',
             'CPU': 'cpu',
             }
    pfx = re.match(r'[a-zA-Z]+', ifname)
    if pfx:
        pfxstr = pfx.group(0)
        if pfxstr in ifmap:
            return ifname.replace(pfxstr, ifmap[pfxstr])

    return ifname


def get_sq_install_dir() -> str:
    '''Return the absolute path of the suzieq installation dir'''
    spec = find_spec('suzieq')
    if spec:
        return os.path.dirname(spec.loader.path)
    else:
        return os.path.abspath('./')


def get_sleep_time(period: str) -> int:
    """Returns the duration in seconds to sleep given a period

    Checking if the period format matches a specified format MUST be
    done by the caller.

    :param period: str, the period of form <value><unit>, '15m', '1h' etc
    :returns: duration to sleep in seconds
    :rtype: int
    """
    _, unit, _ = re.split(r'(\D)', period)
    now = datetime.now()
    nextrun = parse(period, settings={'PREFER_DATES_FROM': 'future'})
    if unit == 'm':
        nextrun = nextrun.replace(second=0)
    elif unit == 'h':
        nextrun = nextrun.replace(minute=0, second=0)
    else:
        nextrun = nextrun.replace(hour=0, minute=0, second=0)

    return (nextrun-now).seconds


def convert_asndot_to_asn(asn: str) -> int:
    """Convert BGP ASN into asdot format

    Convert BGP ASN if a single integer to asdot(<asn_hi>.<asn_lo>)
    format. If input ASN is in asdot format already, it returns it as is.
    If input ASN is < 65535, returns it as is.

    Args:
        asn: ASN to convert

    Returns:
        BGP ASN as 32b integer
    """

    if isinstance(asn, int) or '.' not in asn:
        return asn

    s_asn = asn.split('.')
    return int(s_asn[0])*65536+int(s_asn[1])


def print_version():
    '''Print the suzieq version and return'''
    print(SUZIEQ_VERSION)


def deprecated_table_function_warning(dep_table: str, dep_command: str,
                                      table: str = None,
                                      command: str = None) -> str:
    """Return the string of the warning for a deprecated function

    If both table and command aren't provided, the warning will only
    return that the function is deprecated.
    If instead we provide them, the warning will also contain the new command
    to call

    Args:
        table (str): correct table to run the command
        command (str): correct command to call
        dep_table (str): deprecated table command
        dep_command (str): deprecated command
    """
    warning_str = f"WARNING: '{dep_table} {dep_command}' is deprecated."
    if dep_table and dep_command:
        warning_str += f" Use '{table} {command}' instead."
    return warning_str


def deprecated_command_warning(dep_command: str, dep_sub_command: str,
                               command: str = None,
                               sub_command: str = None) -> str:
    """It's a wrapper for the deprecated_table_function_warning. It is used to
    display a message when the user writes a deprecated command.

    Args:
        dep_command (str): deprecated command
        dep_sub_command (str): deprecated sub command
        command (str, optional): command to use instead. Defaults to None.
        sub_command (str, optional): subcommand to use instead.
        Defaults to None.


    Returns:
        str: deprecated command warning message
    """

    return deprecated_table_function_warning(dep_command, dep_sub_command,
                                             command, sub_command)


def get_default_per_vals() -> Dict:
    """For each pyarrow type get the default type.

    Returns:
        Dict: mapping between type and default value
    """
    return ({
        pa.string(): "",
        pa.int32(): 0,
        pa.int64(): 0,
        pa.float32(): 0.0,
        pa.float64(): 0.0,
        pa.date64(): 0.0,
        pa.bool_(): False,
        pa.list_(pa.string()): [],
        pa.list_(pa.int64()): [],
        pa.binary(): b''
    })


def normalize_junos_field(raw_value):
    """
    Handle Junos fields that sometimes arrive wrapped in a single-item list.
    """

    if isinstance(raw_value, str):
        return raw_value

    elif isinstance(raw_value, list) and raw_value:
        return raw_value[0] or ''

    else:
        return ''


def log_suzieq_info(name: str, c_logger: logging.Logger = None,
                    show_more=False):
    """Log the info about the running component. This function changes the
    logging level so that these info are always shown and then sets it back to
    the original value.

    Args:
        name (str): the name of the running component.
        c_logger (logging.Logger, optional): The logger to use for logging.
            If None the default utils module logger is used. Defaults to None.
        show_more (bool, optional): By defaul the version of SuzieQ and
            of the current Python interpreter are shown. If True, shows
            additional info about the evironment where SuzieQ is running, like
            OS, CPU and memory info. Defaults to False.
    """
    if not c_logger:
        c_logger = logger
    prev_level = c_logger.level
    if prev_level > logging.INFO:
        c_logger.setLevel(logging.INFO)

    info_to_show = '\n|-----------------------------------------------------|'

    info_to_show += f'\nSuzieQ {name} v{SUZIEQ_VERSION} \n' \
        f'Python version: {sys.version}'

    if show_more:
        # Get processor model. This might not work everywhere, if it doesn't
        # rollback to platform.processor()
        cpu_name = None
        try:
            with open('/proc/cpuinfo', 'r') as ifile:
                model_prefix = 'model name'
                while line := ifile.readline():
                    if line.startswith(model_prefix):
                        # The line has format: "model name\t: MODEL\n"
                        cpu_name = line[len(model_prefix) + 3:-1]
        except Exception:
            pass
        if not cpu_name:
            cpu_name = (platform.processor() or '-')

        cpu_freq = psutil.cpu_freq()
        cpu_cores = psutil.cpu_count()
        cpu_info = f'{cpu_name} {cpu_cores} cores - '
        cpu_info += f'freq. {cpu_freq.min:.2f}Mhz - {cpu_freq.max:.2f}Mhz'
        cpu_load_history = ', '.join(
            f'{(c / cpu_cores) * 100:.1f}%' for c in psutil.getloadavg())
        mem_info = psutil.virtual_memory()
        info_to_show += f'\nPlatform: {platform.platform()} \n' \
            f'CPU: {cpu_info} \n' \
            f'CPU load 1m, 5m, 15m: {cpu_load_history}\n' \
            f'Memory: total: {mem_info.total}, available: {mem_info.available}'

    info_to_show += '\n|-----------------------------------------------------|'
    c_logger.info(info_to_show)

    # Warning if the system has less than 2 cores and 16GB of ram
    if show_more and (cpu_cores < 2 or mem_info.total < 16 * (1024 ** 3)):
        c_logger.warning(
            'Minimum recommended system spec is a modern i7-equivalent or '
            'higher with 4 cores and 16 GB RAM')
    if prev_level > logging.INFO:
        c_logger.setLevel(prev_level)


def set_rest_engine(cfg: Dict[str, Any]) -> Tuple[str, str, str, str]:
    """Unpack the rest configuration from the cfg object. It is used to switch
    to rest engine with the right config params

    Args:
        cfg (dict): the configuration object.

    Returns:
        tuple:
            rest_server_ip
            rest_server_port
            rest_transport
            rest_api_key
    """
    restcfg = cfg.get('rest', {})
    rest_server_ip = restcfg.get('address', '127.0.0.1')
    rest_server_port = restcfg.get('port', '80')
    if restcfg.get('no-https', False):
        rest_transport = 'http'
    else:
        rest_transport = 'https'
    rest_api_key = restcfg.get('API_KEY', '')

    return rest_server_ip, rest_server_port, rest_transport, rest_api_key

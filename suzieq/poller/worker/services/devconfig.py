import re

from suzieq.poller.worker.services.service import Service

# RouterOS "/export" keys whose values are secrets. A read group with the
# "sensitive" policy gets them in clear text. Matched case-insensitively
# against the whole key name. Exact names first, then generic suffixes.
_ROUTEROS_SECRET_KEYS = {
    'password', 'private-key', 'preshared-key', 'secret', 'auth-key',
    'authentication-key', 'authentication-password', 'encryption-password',
    'wpa-pre-shared-key', 'wpa2-pre-shared-key', 'passphrase', 'key',
    'psk', 'tcp-md5-key', 'ipsec-secret', 'key-passphrase',
}
_ROUTEROS_SECRET_SUFFIX = ('password', 'passphrase', 'secret', '-key', 'psk')
_ROUTEROS_NOT_SECRET = {'public-key', 'always-allow-password-login'}
# key=value. Value is "quoted" (may contain \" and line continuations), an
# escaped-quote \"value\" (as inside quoted scripts) or a bare token.
_ROUTEROS_KV = re.compile(
    r'(?<![\w.-])(?P<key>[A-Za-z][\w.-]*)='
    r'(?P<val>\\"(?:\\.|[^\\])*?\\"|"(?:\\.|[^"\\])*"|[^\s"\\]+)',
    re.S)
_ROUTEROS_ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
_ROUTEROS_TS = re.compile(r'^# .* by RouterOS\b.*$')


class ConfigService(Service):
    """config service. Different class because minor munging of output"""

    def _common_data_cleaner(self, processed_data, raw_data):
        # The data we get is just a long string that is the config
        # No processing has been performed on the raw data. So processed_data
        # is empty

        data = ''
        output = raw_data[0].get('data', {})
        if isinstance(output, list):
            output = output[0]

        if isinstance(output, dict):
            if 'output' in output.keys():
                data = output.get('output', "")
        else:
            data = output

        lines = data.splitlines()
        lines = list(filter(
            lambda x: not re.search(
                'Time|username|crypto|key-hash|encryption', x),
            lines))

        processed_data = [{'config': '\n'.join(lines)}]

        return processed_data

    @staticmethod
    def _routeros_is_secret(key: str) -> bool:
        key = key.lower()
        if key in _ROUTEROS_NOT_SECRET:
            return False
        return (key in _ROUTEROS_SECRET_KEYS or
                key.endswith(_ROUTEROS_SECRET_SUFFIX))

    @classmethod
    def _routeros_redact(cls, text: str) -> str:
        def repl(match):
            if not cls._routeros_is_secret(match.group('key')):
                val = match.group('val')
                if val.startswith('"'):
                    # scripts etc: secrets may hide inside a quoted value
                    val = '"' + cls._routeros_redact(val[1:-1]) + '"'
                return f"{match.group('key')}={val}"
            return f"{match.group('key')}=<redacted>"
        return _ROUTEROS_KV.sub(repl, text)

    def _clean_routeros_data(self, _, raw_data):
        """RouterOS /export: drop the volatile timestamp, redact secrets"""
        data = raw_data[0].get('data', '')
        if not isinstance(data, str):
            return []
        data = _ROUTEROS_ANSI.sub('', data)
        data = data.replace('\r\n', '\n').replace('\r', '\n')
        lines = data.split('\n')
        # First line is "# <date> by RouterOS <ver>": changes every poll
        lines = [x for i, x in enumerate(lines)
                 if not (i < 3 and _ROUTEROS_TS.match(x))]
        config = self._routeros_redact('\n'.join(lines)).strip('\n')
        return [{'config': config}] if config else []

    def get_diff(self, old, new, add_all):
        """Compare string hashes for fast matches of config
        """

        adds = []
        dels = []

        if old:
            oldcfg = old[0].get('config', '')
        else:
            oldcfg = ''

        if new:
            newcfg = new[0].get('config', '')
        else:
            newcfg = ''

        if oldcfg and not newcfg:
            dels = new
        elif (newcfg and not oldcfg) or add_all:
            adds = new
        else:
            hash_old = hash(oldcfg)
            hash_new = hash(newcfg)
            if hash_old != hash_new:
                adds = new

        return adds, dels

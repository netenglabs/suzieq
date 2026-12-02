from suzieq.poller.worker.services.service import Service
from suzieq.shared.utils import routeros_bool


class TimeService(Service):
    """Time (clock and NTP) service"""

    def _clean_routeros_data(self, processed_data, _):
        for entry in processed_data:
            status = entry.pop('_status', '')
            enabled = entry.pop('_enabled', '')
            synced_server = entry.pop('_syncedServer', '')
            servers = entry.pop('_servers', '')
            offset = entry.pop('_offset', '')

            # Same yes/no vocabulary as the linux timedatectl template
            entry['ntpEnabled'] = 'yes' if routeros_bool(enabled) else 'no'
            entry['ntpSync'] = 'yes' if status == 'synchronized' else 'no'
            # servers is a comma separated list of configured servers
            entry['ntpServer'] = synced_server or servers.split(',')[0]
            # system-offset is in milliseconds, as is iosxr's offset
            entry['offset'] = f'{offset} msec' if offset else ''
        return processed_data

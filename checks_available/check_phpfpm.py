"""PHP-FPM check: one or more pools per server.

Each pool is a config section named PhpFPM, PhpFPM1, PhpFPM2, ... (any section
whose name is "PhpFPM" followed by optional digits). A single [PhpFPM] section
works exactly as before, so existing configs need no change.

    [PhpFPM]
    address: http://127.0.0.1:8888
    stats: /fpm-status
    auth: False
    user: netangels
    pass: bololo
    # optional: the pool's pm.max_children, enables the "% of max children" alert
    max_children: 40
    # optional: override the pool name reported by the status page
    pool_name: www

Every metric carries a "pool" tag (from the "pool:" line of the status page) and a
"pm" tag (static / dynamic / ondemand). Metric names of the previous check are kept.

    phpfpm_up                  1 if the status page was read, 0 if it failed
    phpfpm_conns_per_sec       accepted connections per second
    phpfpm_proc_idle           idle workers
    phpfpm_proc_active         active workers
    phpfpm_proc_total          total workers
    phpfpm_max_active          max active workers since FPM start
    phpfpm_max_children        "max children reached" counter since FPM start
    phpfpm_slow_request        slow requests counter since FPM start
    phpfpm_listen_queue        requests waiting for a free worker right now
    phpfpm_max_listen_queue    highest listen queue since FPM start
    phpfpm_listen_queue_len    size of the socket listen queue
    phpfpm_max_children_config configured pm.max_children (only if max_children is set)

The status page is parsed by field name, not by line position, so plain and
"?full" status output both work, as do future PHP versions that add fields.
"""

import re

import lib.basecheck
import lib.commonclient
import lib.getconfig
import lib.puylogger
import lib.record_rate

check_type = 'php-fpm'
SECTION_RE = re.compile(r'^PhpFPM\d*$')

# status page field -> metric name (gauges and counters published as-is)
FIELDS = (
    ('idle processes', 'phpfpm_proc_idle'),
    ('active processes', 'phpfpm_proc_active'),
    ('total processes', 'phpfpm_proc_total'),
    ('max active processes', 'phpfpm_max_active'),
    ('max children reached', 'phpfpm_max_children'),
    ('slow requests', 'phpfpm_slow_request'),
    ('listen queue', 'phpfpm_listen_queue'),
    ('max listen queue', 'phpfpm_max_listen_queue'),
    ('listen queue len', 'phpfpm_listen_queue_len'),
)

_last_pool = {}  # section -> pool name, so a failed read keeps the same pool label
_last_pm = {}  # section -> process manager, so a failed read stays on the same series

_TAG_UNSAFE = re.compile(r'[^A-Za-z0-9_.\-]')


def tag(value):
    """Tag values go into Influx line protocol unescaped, so keep them simple."""
    v = _TAG_UNSAFE.sub('_', str(value or '').strip())
    return v or 'unknown'


def parse_status(text):
    """Parse the plain-text FPM status page into a dict of field -> value.

    Stops at the first blank line or '*' separator, so the per-process blocks of
    "?full" output are ignored.
    """
    out = {}
    for line in (text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('*'):
            if out:
                break
            continue
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        out[key.strip().lower()] = value.strip()
    return out


def pool_sections():
    return sorted(s for s in lib.getconfig.config.sections() if SECTION_RE.match(s))


def _opt(section, key, default=None):
    cfg = lib.getconfig.config
    if cfg.has_option(section, key):
        v = cfg.get(section, key).strip()
        return v if v != '' else default
    return default


def _number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return float(value)


class Check(lib.basecheck.CheckBase):

    def add(self, name, value, tags):
        self.local_vars.append({'name': name, 'timestamp': self.timestamp, 'value': value,
                                'check_type': check_type, 'extra_tag': dict(tags)})

    def check_pool(self, section):
        url = (_opt(section, 'address', '') or '') + (_opt(section, 'stats', '') or '')
        auth = None
        if str(_opt(section, 'auth', 'False')).lower() == 'true':
            auth = (_opt(section, 'user', '') or '') + ':' + (_opt(section, 'pass', '') or '')
        max_children = _opt(section, 'max_children')
        name_override = _opt(section, 'pool_name')

        body = lib.commonclient.httpget(__name__, url, auth) if url else None
        status = parse_status(body) if body else {}
        pool = tag(name_override or status.get('pool') or _last_pool.get(section) or section)
        _last_pool[section] = pool
        pm = tag(status.get('process manager') or _last_pm.get(section) or 'unknown')
        if status.get('process manager'):
            _last_pm[section] = pm
        tags = {'pool': pool, 'pm': pm}

        if not status or 'accepted conn' not in status:
            lib.puylogger.print_message('%s %s: no PHP-FPM status from %s' % (__name__, section, url))
            self.add('phpfpm_up', 0, tags)
            return

        self.add('phpfpm_up', 1, tags)
        try:  # a rate error must never drop the pool's other metrics
            rate = lib.record_rate.ValueRate().record_value_rate(
                'phpfpm_connections_' + pool, status['accepted conn'], self.timestamp)
        except Exception:
            rate = None
        self.add('phpfpm_conns_per_sec', rate if rate is not None else 0.0, tags)
        for field, metric in FIELDS:
            if field in status:
                try:
                    self.add(metric, _number(status[field]), tags)
                except (TypeError, ValueError):
                    pass
        if max_children:
            try:
                self.add('phpfpm_max_children_config', int(max_children), tags)
            except ValueError:
                lib.puylogger.print_message('%s %s: max_children is not a number: %r'
                                            % (__name__, section, max_children))

    def precheck(self):
        for section in pool_sections():
            try:
                self.check_pool(section)
            except Exception as e:
                lib.puylogger.print_message(__name__ + ' ' + section + ' Error : ' + str(e))

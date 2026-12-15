"""Tests for checks_available/check_phpfpm.py. Run from the repo root: python3 -m pytest tests/"""
import configparser
import os
import sys

import pytest

import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# puypuy's lib reads conf/*.ini from the working directory at import time
_WORK = tempfile.mkdtemp(prefix='puypuy-test-')
os.makedirs(os.path.join(_WORK, 'conf'))
with open(os.path.join(_WORK, 'conf', 'config.ini'), 'w') as _f:
    _f.write("""[SelfConfig]
check_period_seconds: 60
error_handler: 0
log_file: {w}/puypuy.log
log_rotate_seconds: 3600
log_rotate_backups: 1
pid_file: {w}/puypuy.pid
cluster_name: test
host_group: test
tmpdir: {w}
debug_log : False
run_user : nobody
max_cache : 100
location : test
shorthostname : yes

[TSDB]
address: http://127.0.0.1:1
auth: False
user: none
pass: none
database: test
tsdtype: InfluxDB
""".format(w=_WORK))
os.chdir(_WORK)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'checks_available'))

STATUS_WWW = """pool:                 www
process manager:      dynamic
start time:           08/Dec/2026:19:26:35 +0000
start since:          138616
accepted conn:        45311
listen queue:         0
max listen queue:     0
listen queue len:     0
idle processes:       35
active processes:     1
total processes:      36
max active processes: 39
max children reached: 0
slow requests:        0
memory peak:          224399360
"""

STATUS_SHOP_FULL = """pool:                 shop
process manager:      static
start time:           11/Dec/2026:12:13:11 +0000
start since:          26
accepted conn:        13
listen queue:         9
max listen queue:     9
listen queue len:     64
idle processes:       0
active processes:     3
total processes:      3
max active processes: 3
max children reached: 0
slow requests:        2

************************
pid:                  101
state:                Running
"""


@pytest.fixture
def check(monkeypatch, tmp_path):
    import lib.getconfig
    import lib.commonclient
    cfg = configparser.RawConfigParser()
    cfg.read_string("""
[SelfConfig]
cluster_name: c
host_group: g
location: l
error_handler: 0
[PhpFPM]
address: http://127.0.0.1:8888
stats: /fpm-status
auth: False
user: u
pass: p
[PhpFPM1]
address: http://127.0.0.1:8888
stats: /fpm-status-shop
auth: False
user: u
pass: p
max_children: 3
[PhpFPM2]
address: http://127.0.0.1:1
stats: /gone
auth: False
user: u
pass: p
pool_name: legacy pool
[PhpFPMish]
address: http://ignored
stats: /x
""")
    monkeypatch.setattr(lib.getconfig, 'config', cfg)
    pages = {'http://127.0.0.1:8888/fpm-status': STATUS_WWW,
             'http://127.0.0.1:8888/fpm-status-shop': STATUS_SHOP_FULL}
    monkeypatch.setattr(lib.commonclient, 'httpget', lambda name, url, auth=None: pages.get(url))
    import check_phpfpm
    return check_phpfpm


def rows_by(rows):
    return {(r['extra_tag']['pool'], r['name']): r['value'] for r in rows}


def test_parse_by_field_name_ignores_full_process_blocks(check):
    s = check.parse_status(STATUS_SHOP_FULL)
    assert s['pool'] == 'shop' and s['listen queue'] == '9' and s['slow requests'] == '2'
    assert 'pid' not in s and 'state' not in s


def test_only_phpfpm_sections_are_pools(check):
    assert check.pool_sections() == ['PhpFPM', 'PhpFPM1', 'PhpFPM2']


def test_each_pool_tagged_with_name_from_status_page(check):
    r = rows_by(check.Check().runcheck())
    assert r[('www', 'phpfpm_proc_idle')] == 35 and r[('www', 'phpfpm_proc_total')] == 36
    assert r[('shop', 'phpfpm_listen_queue')] == 9 and r[('shop', 'phpfpm_listen_queue_len')] == 64
    assert r[('shop', 'phpfpm_slow_request')] == 2


def test_pm_tag_and_existing_metric_names_kept(check):
    rows = check.Check().runcheck()
    names = {x['name'] for x in rows if x['extra_tag']['pool'] == 'www'}
    for n in ('phpfpm_conns_per_sec', 'phpfpm_proc_idle', 'phpfpm_proc_active', 'phpfpm_proc_total',
              'phpfpm_max_active', 'phpfpm_max_children', 'phpfpm_slow_request'):
        assert n in names
    assert {x['extra_tag']['pm'] for x in rows if x['extra_tag']['pool'] == 'shop'} == {'static'}


def test_max_children_config_only_when_set(check):
    r = rows_by(check.Check().runcheck())
    assert r[('shop', 'phpfpm_max_children_config')] == 3
    assert ('www', 'phpfpm_max_children_config') not in r


def test_unreachable_pool_reports_down_not_zero_workers(check):
    r = rows_by(check.Check().runcheck())
    assert r[('legacy_pool', 'phpfpm_up')] == 0
    assert not [k for k in r if k[0] == 'legacy_pool' and k[1] != 'phpfpm_up']
    assert r[('www', 'phpfpm_up')] == 1 and r[('shop', 'phpfpm_up')] == 1


def test_tag_values_safe_for_line_protocol(check):
    assert check.tag('my pool,a=b') == 'my_pool_a_b'
    assert check.tag('') == 'unknown'


def test_failed_read_keeps_pool_and_pm_labels(check, monkeypatch):
    """One failed read must land on the same series, not a new pm=unknown one."""
    import lib.commonclient
    check.Check().runcheck()  # www read ok: pm=dynamic
    monkeypatch.setattr(lib.commonclient, 'httpget', lambda name, url, auth=None: None)
    rows = check.Check().runcheck()
    www = [r for r in rows if r['extra_tag']['pool'] == 'www']
    assert [(r['name'], r['value'], r['extra_tag']['pm']) for r in www] == [('phpfpm_up', 0, 'dynamic')]

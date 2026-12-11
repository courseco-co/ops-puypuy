#!/usr/bin/env python3
"""Generates phpfpm-dashboard.json (PHP-FPM, per server and per pool).

Layout and style follow the existing Apache / NginX dashboards: Group and Host
variables, a workers donut, stat tiles, and time series with a table legend on the
right. Adds a Pool variable. Queries are PromQL against VictoriaMetrics, which stores
puypuy's Influx points as <name>_value.
"""

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "${datasource}"}
SEL = 'group="$group", host=~"$host", pool=~"$pool"'
SHORT = '"host", "$1", "host", "(.*?)\\\\.(ideabubble\\\\.net|sensestack\\\\.ie)"'

_id = 0


def nid():
    global _id
    _id += 1
    return _id


def short(expr):
    """Trim the domain from host names in legends, like the Apache/NginX dashboards."""
    return 'label_replace(%s, %s)' % (expr, SHORT)


def target(ref, expr, legend, instant=False, fmt=None):
    t = {"refId": ref, "datasource": DS, "expr": expr, "legendFormat": legend,
         "range": not instant, "instant": instant, "editorMode": "code"}
    if fmt:
        t["format"] = fmt
    return t


def timeseries(title, targets, x, y, w, h, unit=None, desc="", overrides=None, minv=None):
    defaults = {
        "color": {"mode": "palette-classic"},
        "custom": {"drawStyle": "line", "lineWidth": 1, "fillOpacity": 10, "showPoints": "auto",
                   "spanNulls": False, "axisSoftMin": 0 if minv is None else minv},
        "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None}]},
    }
    if unit:
        defaults["unit"] = unit
    return {
        "id": nid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": {"legend": {"calcs": ["lastNotNull"], "displayMode": "table", "placement": "right",
                               "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def stat(title, expr, x, y, w, h, desc="", unit=None, steps=None, mappings=None, color_mode="value"):
    defaults = {"thresholds": {"mode": "absolute",
                               "steps": steps or [{"color": "green", "value": None}]},
                "color": {"mode": "thresholds"}}
    if unit:
        defaults["unit"] = unit
    if mappings:
        defaults["mappings"] = mappings
    return {
        "id": nid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target("A", expr, "", instant=True)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": color_mode, "graphMode": "none", "justifyMode": "center",
                    "textMode": "value", "orientation": "auto"},
    }


def build():
    red_if_positive = [{"color": "green", "value": None}, {"color": "red", "value": 1}]
    panels = [
        {
            "id": nid(), "type": "piechart", "title": "Workers", "datasource": DS,
            "description": "Active and idle workers right now, for the selected host and pools.",
            "gridPos": {"x": 0, "y": 0, "w": 6, "h": 7},
            "targets": [target("A", 'sum(phpfpm_proc_active_value{%s})' % SEL, "Active", instant=True),
                        target("B", 'sum(phpfpm_proc_idle_value{%s})' % SEL, "Idle", instant=True)],
            "fieldConfig": {"defaults": {"color": {"mode": "palette-classic"}}, "overrides": []},
            "options": {"pieType": "donut", "displayLabels": ["value", "name"],
                        "legend": {"displayMode": "table", "placement": "right", "showLegend": True,
                                   "values": ["value"]},
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "tooltip": {"mode": "multi", "sort": "none"}},
        },
        stat("Requests / sec", 'sum(phpfpm_conns_per_sec_value{%s})' % SEL, 6, 0, 4, 7,
             desc="Accepted connections per second across the selected pools.", unit="reqps"),
        stat("Pools down", 'count(phpfpm_up_value{%s} == 0) or vector(0)' % SEL, 10, 0, 3, 7,
             desc="Pools whose status page puypuy could not read.", steps=red_if_positive,
             color_mode="background"),
        stat("Requests queued", 'sum(phpfpm_listen_queue_value{%s}) or vector(0)' % SEL, 13, 0, 3, 7,
             desc="Requests waiting for a free worker right now. Reported for TCP listeners only; "
                  "unix-socket pools always show 0, so watch 'Idle workers' for those.",
             steps=red_if_positive, color_mode="background"),
        stat("Max children reached (24h)",
             'sum(increase(phpfpm_max_children_value{%s}[24h])) or vector(0)' % SEL, 16, 0, 4, 7,
             desc="How many times FPM hit pm.max_children in the last 24 hours "
                  "(dynamic and ondemand pools).", steps=red_if_positive, color_mode="background"),
        stat("Highest worker use", 'max(phpfpm_proc_active_value{%s} / phpfpm_max_children_config_value{%s})'
             % (SEL, SEL), 20, 0, 4, 7,
             desc="Highest active / pm.max_children across the selected pools. Needs max_children "
                  "set in puypuy's [PhpFPM*] section.", unit="percentunit",
             steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.8},
                    {"color": "red", "value": 0.95}], color_mode="background"),
    ]

    y = 7
    pools = {
        "id": nid(), "type": "table", "title": "Pools", "datasource": DS,
        "description": "One row per pool. Red means the status page can't be read or workers are exhausted.",
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 8},
        "targets": [
            target("A", 'max by (host, pool, pm) (phpfpm_up_value{%s})' % SEL, "", True, "table"),
            target("B", 'max by (host, pool, pm) (phpfpm_proc_active_value{%s})' % SEL, "", True, "table"),
            target("C", 'max by (host, pool, pm) (phpfpm_proc_idle_value{%s})' % SEL, "", True, "table"),
            target("D", 'max by (host, pool, pm) (phpfpm_proc_total_value{%s})' % SEL, "", True, "table"),
            target("E", 'max by (host, pool, pm) (phpfpm_max_children_config_value{%s})' % SEL, "", True, "table"),
            target("F", 'max by (host, pool, pm) (phpfpm_proc_active_value{%s} / phpfpm_max_children_config_value{%s})'
                   % (SEL, SEL), "", True, "table"),
            target("G", 'max by (host, pool, pm) (phpfpm_listen_queue_value{%s})' % SEL, "", True, "table"),
            target("H", 'max by (host, pool, pm) (increase(phpfpm_max_children_value{%s}[24h]))' % SEL, "", True, "table"),
            target("I", 'max by (host, pool, pm) (increase(phpfpm_slow_request_value{%s}[24h]))' % SEL, "", True, "table"),
        ],
        "transformations": [
            {"id": "merge", "options": {}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True},
                "renameByName": {"host": "Host", "pool": "Pool", "pm": "PM", "Value #A": "Status",
                                 "Value #B": "Active", "Value #C": "Idle", "Value #D": "Total",
                                 "Value #E": "pm.max_children", "Value #F": "Use",
                                 "Value #G": "Queued", "Value #H": "Max children reached (24h)",
                                 "Value #I": "Slow requests (24h)"},
                "indexByName": {"host": 0, "pool": 1, "pm": 2, "Value #A": 3, "Value #B": 4, "Value #C": 5,
                                "Value #D": 6, "Value #E": 7, "Value #F": 8, "Value #G": 9,
                                "Value #H": 10, "Value #I": 11}}},
            {"id": "sortBy", "options": {"sort": [{"field": "Use", "desc": True}]}},
        ],
        "fieldConfig": {"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}},
                                     "decimals": 0}, "overrides": [
            {"matcher": {"id": "byName", "options": "Status"}, "properties": [
                {"id": "mappings", "value": [{"type": "value", "options": {
                    "1": {"text": "Up", "color": "green"}, "0": {"text": "Status unreadable", "color": "red"}}}]},
                {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}}]},
            {"matcher": {"id": "byName", "options": "Use"}, "properties": [
                {"id": "unit", "value": "percentunit"}, {"id": "decimals", "value": 0},
                {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                    {"color": "green", "value": None}, {"color": "orange", "value": 0.8}, {"color": "red", "value": 0.95}]}},
                {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}}]},
            {"matcher": {"id": "byName", "options": "Idle"}, "properties": [
                {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                    {"color": "red", "value": None}, {"color": "transparent", "value": 1}]}},
                {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
            {"matcher": {"id": "byRegexp", "options": "Queued|Max children reached.*"}, "properties": [
                {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                    {"color": "transparent", "value": None}, {"color": "red", "value": 1}]}},
                {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
        ]},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }
    panels.append(pools)

    y += 8
    legend = "{{host}} {{pool}}"
    panels += [
        timeseries("Active workers", [
            target("A", short('phpfpm_proc_active_value{%s}' % SEL), legend + " active"),
            target("B", short('phpfpm_max_children_config_value{%s}' % SEL), legend + " limit"),
        ], 0, y, 12, 8, desc="Active workers per pool, with the pool's pm.max_children as a dashed line.",
            overrides=[{"matcher": {"id": "byRegexp", "options": ".* limit"}, "properties": [
                {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
                {"id": "custom.fillOpacity", "value": 0}]}]),
        timeseries("Idle workers", [target("A", short('phpfpm_proc_idle_value{%s}' % SEL), legend)],
                   12, y, 12, 8, desc="Idle workers per pool. Sitting at 0 means the pool is saturated."),
    ]
    y += 8
    panels += [
        timeseries("Requests queued", [
            target("A", short('phpfpm_listen_queue_value{%s}' % SEL), legend),
        ], 0, y, 8, 7, desc="Requests waiting for a free worker (TCP listeners only)."),
        timeseries("Requests per second", [target("A", short('phpfpm_conns_per_sec_value{%s}' % SEL), legend)],
                   8, y, 8, 7, unit="reqps"),
        timeseries("Max children reached / slow requests (per 5m)", [
            target("A", short('increase(phpfpm_max_children_value{%s}[5m])' % SEL), legend + " max children"),
            target("B", short('increase(phpfpm_slow_request_value{%s}[5m])' % SEL), legend + " slow"),
        ], 16, y, 8, 7, desc="New events in each 5-minute window. Counters reset when FPM restarts; "
                              "increase() handles that."),
    ]

    var = lambda name, label, query, multi: {  # noqa: E731
        "name": name, "label": label, "type": "query", "datasource": DS,
        "query": {"query": query, "refId": name}, "definition": query, "refresh": 2,
        "multi": multi, "includeAll": multi, "allValue": ".*" if multi else None, "sort": 1,
        "current": {"text": "All", "value": "$__all"} if multi else {},
    }
    templating = [
        {"name": "datasource", "label": "Data source", "type": "datasource", "query": "prometheus",
         "current": {"text": "Victoria", "value": "dfotdlod1zpc0f"}, "hide": 0},
        var("group", "Group", "label_values(phpfpm_up_value, group)", False),
        var("host", "Host", 'label_values(phpfpm_up_value{group="$group"}, host)', True),
        var("pool", "Pool", 'label_values(phpfpm_up_value{group="$group", host=~"$host"}, pool)', True),
    ]

    return {
        "title": "PHP-FPM", "uid": "php-fpm", "tags": ["php-fpm", "puypuy"],
        "editable": True, "schemaVersion": 39, "graphTooltip": 1,
        "time": {"from": "now-1h", "to": "now"}, "refresh": "10s",
        "templating": {"list": templating}, "annotations": {"list": []}, "panels": panels,
    }


if __name__ == "__main__":
    out = Path(__file__).with_name("phpfpm-dashboard.json")
    out.write_text(json.dumps(build(), indent=2) + "\n")
    print("wrote", out)

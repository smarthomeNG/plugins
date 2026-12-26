#!/usr/bin/env python3
# vim: set encoding=utf-8 tabstop=4 softtabstop=4 shiftwidth=4 expandtab
#########################################################################
#  This file is part of SmartHomeNG.
#
#  db_addon plugin - interplay with native retention of the database plugin
#########################################################################

"""
TimescaleDB native retention of the database plugin (``timescale_native_retention``)
drops raw data older than its threshold and keeps continuous aggregates instead.
db_addon takes the meter readings of its consumption and meter reading functions from
those aggregates once the raw data is gone - except where the database item has no
aggregate, or an ignore value filters the readings (aggregates hold no rows to filter).
Such items return no values for periods whose raw data is gone.

All other queries read raw data only. A period which begins before the oldest raw entry is
computed from what is left of it, and a warning says so. Finding nothing in it gives no value,
rather than 0.
"""

from dataclasses import dataclass

# db_addon_fct categories/sub-categories whose results are built from meter readings
METER_READING_CATEGORIES = frozenset({'verbrauch', 'zaehler'})
# query functions reading the latest value up to a point, older raw data does not matter to them
LATEST_READING_FUNCS = frozenset({'last', 'last_before'})


@dataclass(frozen=True, slots=True)
class DbAddonFunction:
    """One db_addon item and the category of its db_addon_fct.

    :ivar item_path: path of the db_addon item.
    :ivar cat: category of the function as in item_attributes_master.py, e.g. 'verbrauch',
        'zaehler', 'serie'.
    :ivar sub_cat: sub-category, e.g. 'verbrauch' for 'serie_verbrauch_tag_30d', or None.
    :ivar from_aggregate: whether its readings can come from a continuous aggregate once
        the raw data is gone.
    """

    item_path: str
    cat: str
    sub_cat: str | None
    from_aggregate: bool


def native_retention_warning(retention_active: bool, functions: list[DbAddonFunction]) -> str | None:
    """Warning text for the log if native retention drops raw data some of *functions*
    need and cannot replace from an aggregate, None otherwise.

    :param retention_active: whether native retention is configured or active in the
        database the db_addon instance reads from.
    :param functions: the db_addon items of the instance.
    """
    affected = [
        f.item_path for f in functions if {f.cat, f.sub_cat} & METER_READING_CATEGORIES and not f.from_aggregate
    ]
    if not retention_active or not affected:
        return None
    return (
        'Native retention of the database plugin (timescale_native_retention) drops raw data older than its '
        'threshold: '
        f'{len(affected)} consumption/meter reading item(s) cannot fall back to a continuous aggregate and will have '
        f'no values for periods whose raw data is gone ({", ".join(affected)}). Their database item needs a '
        "database_maxage_action other than 'delete', and no ignore value (ignore_0, db_addon_ignore_value) may "
        'apply - or set timescale_native_retention: false in the database plugin.'
    )


def raw_data_dropped(ts: int, oldest_raw: int | None, oldest_aggregate: int | None, interval_ms: int) -> bool:
    """True if native retention has dropped the raw data of the item at *ts*.

    :param ts: time in milliseconds.
    :param oldest_raw: time of the oldest raw entry of the item, None if none is left.
    :param oldest_aggregate: start of the oldest bucket of its continuous aggregate, None without.
    :param interval_ms: bucket width of the aggregate.
    """
    if oldest_aggregate is None:
        return False
    if oldest_raw is None:
        return True
    # only a bucket which ends before the oldest raw entry tells that entries are gone
    return oldest_aggregate + interval_ms <= oldest_raw and ts < oldest_raw


def reads_dropped_raw_data(
    func: str, ts_start: int, ts_end: int, oldest_raw: int | None, oldest_aggregate: int | None, interval_ms: int
) -> bool:
    """True if a query of the raw data needs entries which native retention has dropped.

    :param func: query function.
    :param ts_start: begin of the queried period in milliseconds.
    :param ts_end: end of the queried period in milliseconds.
    :param oldest_raw: time of the oldest raw entry of the item, None if none is left.
    :param oldest_aggregate: start of the oldest bucket of its continuous aggregate, None without.
    :param interval_ms: bucket width of the aggregate.
    """
    ts = ts_end if func in LATEST_READING_FUNCS else ts_start
    return raw_data_dropped(ts, oldest_raw, oldest_aggregate, interval_ms)

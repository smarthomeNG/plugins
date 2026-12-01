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
"""

from dataclasses import dataclass

# db_addon_fct categories/sub-categories whose results are built from meter readings
METER_READING_CATEGORIES = frozenset({'verbrauch', 'zaehler'})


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

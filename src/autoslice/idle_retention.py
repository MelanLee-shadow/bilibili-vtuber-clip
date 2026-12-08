"""The one idle window after which unused regenerable runtime state is reclaimable.

runtime_gc applies it to media and run intermediates, and the completed-review
cache applies it to answers nobody has read since: both are state that costs
only a regeneration when it is asked for again after the window.
"""

DAY = 86400
IDLE_DAYS = 7
IDLE_DAYS_UNDER_CAPACITY_PRESSURE = 2


def idle_retention_seconds(pressure: bool) -> int:
    return (IDLE_DAYS_UNDER_CAPACITY_PRESSURE if pressure else IDLE_DAYS) * DAY

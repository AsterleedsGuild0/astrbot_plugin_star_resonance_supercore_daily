"""Command-group gate shared with AstrBot's independently instantiated filters."""
from __future__ import annotations

from astrbot.api.event import filter

from .store import Store

store: Store | None = None


class BoundGroupFilter(filter.CustomFilter):
    def filter(self, event, cfg) -> bool:
        group_id = str(event.get_group_id() or "")
        platform_id = str(event.get_platform_id() or "")
        return bool(group_id and store is not None and store.is_bound(platform_id, group_id))

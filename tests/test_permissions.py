import asyncio
from types import SimpleNamespace

from core import permissions


class Event:
    def __init__(self, sender="1001", group=None, admin=False):
        self._sender = sender
        self._group = group
        self._admin = admin

    def get_sender_id(self):
        return self._sender

    def is_admin(self):
        return self._admin

    async def get_group(self):
        return self._group


def run(coro):
    return asyncio.run(coro)


def test_group_owner_is_admin():
    group = SimpleNamespace(group_owner="1001", group_admins=[])
    assert run(permissions.is_group_admin(Event(group=group))) is True


def test_group_admin_list():
    group = SimpleNamespace(group_owner="2000", group_admins=["1001"])
    assert run(permissions.is_group_admin(Event(group=group))) is True


def test_regular_member_is_not_group_admin():
    group = SimpleNamespace(group_owner="2000", group_admins=["3000"])
    assert run(permissions.is_group_admin(Event(group=group))) is False


def test_missing_group_returns_false():
    assert run(permissions.is_group_admin(Event(group=None))) is False


def test_astrbot_admin_can_manage():
    assert run(permissions.can_manage_group(Event(admin=True))) is True

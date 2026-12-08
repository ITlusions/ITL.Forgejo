"""Fixtures live in clustertrust.fakes; re-exported so pytest discovers them."""

from clustertrust.fakes import client, world

__all__ = ["client", "world"]  # re-exported so pytest finds the fixtures

__all__ = ["client", "world"]

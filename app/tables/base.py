"""Declarative base shared by every table module.

Kept in its own module so migrations can import one stable base and then import
each table module explicitly, without relying on an import cycle through a model.
"""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass

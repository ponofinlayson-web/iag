"""IdCounter: one row per table that hands out sequence numbers in Python.

The database's own sequences would be the natural tool, but the tests run
on SQLite, which has none; a counter row behaves the same on both engines
and keeps the guarantee that matters: a number is never handed out twice.
"""
from __future__ import annotations

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class IdCounter(Base):
    __tablename__ = "id_counters"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    def __repr__(self) -> str:
        return f"<IdCounter {self.name}: {self.value}>"

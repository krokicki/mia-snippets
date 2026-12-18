"""The snippet contract (SPEC.md section 2)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal, Protocol

import numpy as np

SPEC_VERSION = 1
# The letters a reader's array may have as axes. The worker reads the same file from a round's snapshot, so a
# round knows whether its harness reads a time axis.
AXES = (Path(__file__).parent / "AXES").read_text().strip()
CROP = 256          # default crop edge in y and x; a raw smaller than it is cropped at its own extent (SPEC §6.2)


class BudgetExceeded(RuntimeError):
    """The job's byte cap would be passed."""


class HostNotAllowed(RuntimeError):
    """A URL or redirect hop leaves the hosts the job was granted."""

    def __init__(self, host: str, chain: list[str]):
        super().__init__(f"host {host!r} is not allowed (requests: {' -> '.join(chain)})")
        self.host, self.chain = host, chain


class NeedsFetch(Exception):
    """This file can't be read by range (a deflated zip member, a server ignoring Range): use `io.fetch`."""


@dataclass(frozen=True)
class Source:
    urls: tuple[str, ...]
    params: dict


class IO(Protocol):
    """The only way a snippet reads bytes. Counts network bytes against the job's cap, checks every redirect
    hop's host, records validators for provenance. Implemented by mia_harness.io.IO."""

    def open(self, url: str) -> BinaryIO: ...     # seekable, range-backed; raises NeedsFetch when ranges won't do
    def fetch(self, url: str) -> Path: ...        # the whole file, staged once
    def list(self, url: str) -> list[str]: ...    # a zip's members, or an HTTP directory index's names
    def expand(self, url: str) -> list[str]: ...  # a `<zip>::<glob>` or `<dir>/::<glob>` url as its files, sorted
    # several reads at once, in the order asked: a url (the whole file) or (url, start, end); None for a file that
    # is not there. A harness pinned before this method has none: ask `getattr(io, "read_many", None)` (SPEC §2)
    def read_many(self, reads: list[str | tuple[str, int, int]]) -> list[bytes | None]: ...


class Array(Protocol):
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype
    voxel_size_nm: dict[str, float] | None
    access: Literal["chunk", "plane", "frame", "file"]
    # optional `scales`: the coarser scales the same source stores, each the whole-number factor per axis against
    # this array and the params that open it through the same snippet (SPEC §2):
    # [{"factors": {"y": 2, "x": 2}, "params": {"scale": 1}}]. Plain data: a harness pinned before it ignores it.

    def read(self, region: dict[str, int | slice]) -> np.ndarray: ...   # `t` is always an index: one frame a read


ACCESS = ("chunk", "plane", "frame", "file")


def check_array(a: Array) -> None:
    """axes ⊆ tczyx, unique, contain y and x, len(axes) == len(shape), access valid. Raises ValueError."""
    if not (set(a.axes) <= set(AXES) and len(set(a.axes)) == len(a.axes) and {"y", "x"} <= set(a.axes)):
        raise ValueError(f"bad axes {a.axes!r}")
    if len(a.axes) != len(a.shape):
        raise ValueError(f"axes {a.axes!r} do not match shape {a.shape}")
    if a.access not in ACCESS:
        raise ValueError(f"bad access {a.access!r}")

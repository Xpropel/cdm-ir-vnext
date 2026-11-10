"""Executable end-to-end product slices."""

from .vertical_slices import (
    ClosureAcceptanceSummary,
    SliceExecution,
    VerticalSliceRunner,
    generate_closure_summary,
)

__all__ = [
    "ClosureAcceptanceSummary",
    "SliceExecution",
    "VerticalSliceRunner",
    "generate_closure_summary",
]

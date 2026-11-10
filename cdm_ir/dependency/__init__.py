"""Fine-grained dependency tracking and invalidation."""

from .graph import (
    Change,
    DependencyGraph,
    InvalidationEngine,
    InvalidationResult,
    mandatory_consumer_dependencies,
)

__all__ = [
    "Change",
    "DependencyGraph",
    "InvalidationEngine",
    "InvalidationResult",
    "mandatory_consumer_dependencies",
]

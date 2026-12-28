"""Git-native, registry-free research experiment explorer."""

from typing import TYPE_CHECKING

from .errors import (
    FileTooLargeError,
    GitError,
    GitTimeoutError,
    GraphError,
    InvalidArgumentError,
    ListingLimitError,
    ManifestError,
    NotFoundError,
    RefConflictError,
    RepositoryError,
    ScientistError,
    UnsupportedContentError,
    UnsupportedPathError,
)

if TYPE_CHECKING:
    from .models import (
        Edge,
        Experiment,
        ExperimentGraph,
        ExperimentManifest,
        ExternalReference,
        FileEntry,
        FileKind,
        FileListing,
        NewExperiment,
        ParentRef,
        Relationship,
        TextFile,
    )
    from .repository import ResearchRepository


def __getattr__(name: str):
    """Defer repository and schema imports for the loopback-only CLI commands."""
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name == "ResearchRepository":
        from .repository import ResearchRepository

        value = ResearchRepository
    else:
        from . import models

        value = getattr(models, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "Edge",
    "Experiment",
    "ExperimentGraph",
    "ExperimentManifest",
    "ExternalReference",
    "FileEntry",
    "FileKind",
    "FileListing",
    "FileTooLargeError",
    "GitError",
    "GitTimeoutError",
    "GraphError",
    "InvalidArgumentError",
    "ListingLimitError",
    "ManifestError",
    "NewExperiment",
    "NotFoundError",
    "ParentRef",
    "RefConflictError",
    "Relationship",
    "RepositoryError",
    "ResearchRepository",
    "ScientistError",
    "TextFile",
    "UnsupportedContentError",
    "UnsupportedPathError",
]

__version__ = "0.1.0"

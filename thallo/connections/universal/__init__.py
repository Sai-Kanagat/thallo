"""Safe, transport-neutral primitives for universal CRM and webhook adapters.

This package maps records and signs envelopes. It deliberately has no network
transport, destination URL, or secret-resolution path.
"""

from .codec import Envelope, EnvelopeCodec, MemoryReplayStore, ReplayStore, UniversalError
from .mapping import CsvRefused, FieldMapping, SafeMapping, export_csv, import_csv

__all__ = [
    "CsvRefused", "Envelope", "EnvelopeCodec", "FieldMapping", "MemoryReplayStore", "ReplayStore",
    "SafeMapping", "UniversalError", "export_csv", "import_csv",
]

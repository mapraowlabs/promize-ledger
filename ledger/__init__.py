"""Commitment Ledger v1: a local, append-only commitment register.

The package is deliberately stdlib-only (Python 3 + sqlite3) so the whole
service is one process and one file.
"""

__version__ = "0.1.0"

SCHEMA_VERSION = 1

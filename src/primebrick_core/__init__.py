"""primebrick-core — Python implementation of the Primebrick core contracts.

Conformance is measured against primebrick-v3-fabric-spec golden vectors,
never assumed. See AGENTS.md for the hard invariants.
"""

from primebrick_core.ext_json import dumps, loads, ExtJsonError, RFC7807StatusInt

__version__ = "0.1.0"

__all__ = ["dumps", "loads", "ExtJsonError", "RFC7807StatusInt", "__version__"]

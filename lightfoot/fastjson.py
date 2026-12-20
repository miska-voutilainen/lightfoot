"""JSON for request bodies, with the standard library.

Lightfoot used orjson here until 1.0.2. It was dropped because of memory-safety advisories
against every orjson release up to 3.13.0 (PYSEC-2026-4403 to 4406), and it stays unused
even where an older install left it behind. It can come back, with a minimum version that
has the fixes. Mixing JSON libraries is safe for the prompt cache: the API caches parsed
content, not JSON formatting.
"""

from __future__ import annotations

import json


def loads(data: bytes):
    """Parse a JSON request or response body."""
    return json.loads(data)


def dumps(obj) -> bytes:
    """Compact JSON bytes, escaping only when the text holds lone surrogates."""
    try:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:  # lone surrogates: escaped output
        return json.dumps(obj, ensure_ascii=True, separators=(",", ":")).encode("ascii")

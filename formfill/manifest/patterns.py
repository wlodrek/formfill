"""Manifest regexes use the portable ``(?<name>...)`` named-group syntax (ECMAScript / PCRE / .NET)
so manifests stay language neutral. Python spells it ``(?P<name>...)``; this module bridges the two."""

from __future__ import annotations

import re
from functools import lru_cache

_NAMED_GROUP = re.compile(r"\(\?<(?=[A-Za-z_])")  # not lookbehind (?<= / (?<!


@lru_cache(maxsize=None)
def compile_pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(_NAMED_GROUP.sub("(?P<", pattern))

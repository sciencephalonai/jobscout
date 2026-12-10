"""Trip-wire: the docker-compose Weaviate server must satisfy the client's version floor.

weaviate-client 4.25 refuses servers older than 1.32 at connect time, even with
skip_init_checks, so a fresh install against docker-compose's 1.27 server failed
at startup while CI (which never connects) stayed green.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import weaviate.connect.v4 as client_v4

ROOT = Path(__file__).resolve().parents[2]


def test_compose_weaviate_meets_client_floor() -> None:
    compose = (ROOT / "docker-compose.yml").read_text()
    tag = re.search(r"^\s*image:\s*\S*semitechnologies/weaviate:1\.(\d+)\.(\d+)", compose, re.M)
    assert tag, "docker-compose.yml: expected a pinned `semitechnologies/weaviate:1.X.Y` image"
    server = (int(tag.group(1)), int(tag.group(2)))
    # ponytail: reads the floor from client source; if the client stops expressing it
    # this way the regex finds nothing and the test fails loudly, not silently.
    src = inspect.getsource(client_v4)
    floors = [
        (int(minor), int(patch or 0))
        for minor, patch in re.findall(r"is_lower_than\(1, (\d+)(?:, (?:patch=)?(\d+))?", src)
    ]
    assert floors, "could not find weaviate-client's server version floor"
    floor = max(floors)
    assert server >= floor, (
        f"docker-compose runs Weaviate 1.{server[0]}.{server[1]}, but the installed "
        f"weaviate-client requires 1.{floor[0]}.{floor[1]}+. Bump the image or keep the "
        "client pin in pyproject.toml."
    )

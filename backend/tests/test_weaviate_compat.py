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
    server_minor = int(re.search(r"semitechnologies/weaviate:1\.(\d+)", compose).group(1))
    # ponytail: reads the floor from client source; if the client stops expressing it
    # this way the regex finds nothing and the test fails loudly, not silently.
    floors = [int(m) for m in re.findall(r"is_lower_than\(1, (\d+)", inspect.getsource(client_v4))]
    assert floors, "could not find weaviate-client's server version floor"
    assert server_minor >= max(floors), (
        f"docker-compose runs Weaviate 1.{server_minor}, but the installed weaviate-client "
        f"requires 1.{max(floors)}+. Bump the image or keep the client pin in pyproject.toml."
    )

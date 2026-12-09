# Known advisories

Build/test warnings that are **triaged and accepted**, not ignored. Each has a
decision and a trip-wire (a test) that fails when the upstream cause goes away.
`scripts/check.sh` stays green; these are advisory only.

## Open advisories

- **`weaviate-client` pinned `<4.25`:** 4.25.0 refuses any Weaviate server older
  than 1.32 at connect time, even with `skip_init_checks=True`, and
  `docker-compose.yml` runs 1.27.27. A fresh `pip install .` therefore failed
  at backend startup while CI (which never connects to Weaviate) stayed green.
  Decision: pin the client rather than jump the local server five minor
  versions under an existing data volume. Trip-wire:
  `backend/tests/test_weaviate_compat.py` fails if the compose image is older
  than the installed client's floor. To lift the pin, export the index
  (`scripts/export_weaviate.py`), bump the compose image to 1.32+, then raise
  the pin.

## Resolved

- **`google-genai` `_UnionGenericAlias` DeprecationWarning:** the canary
  tripped. Current `google-genai` no longer imports the private name, so the
  `filterwarnings` entry and the canary test were removed.
- **Starlette `TestClient` `httpx` to `httpx2` deprecation:** the canary
  tripped. `google-genai` and `openai` now require `httpx2`, so Starlette uses
  it and no longer warns. The `filterwarnings` entry and the canary test were
  removed.

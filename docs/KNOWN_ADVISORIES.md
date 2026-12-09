# Known advisories

Build/test warnings that are **triaged and accepted**, not ignored. Each has a
decision and a trip-wire (a test) that fails when the upstream cause goes away.
`scripts/check.sh` stays green; these are advisory only.

## Open advisories

None.

## Resolved

- **`google-genai` `_UnionGenericAlias` DeprecationWarning:** the canary
  tripped. Current `google-genai` no longer imports the private name, so the
  `filterwarnings` entry and the canary test were removed.
- **Starlette `TestClient` `httpx` to `httpx2` deprecation:** the canary
  tripped. `google-genai` and `openai` now require `httpx2`, so Starlette uses
  it and no longer warns. The `filterwarnings` entry and the canary test were
  removed.

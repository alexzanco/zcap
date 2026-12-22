# zcap outcome evals

This private workspace package measures how real agents use a deterministic
fixture capability. Live runs call Gemini; the default test suite uses an
injected scripted client and makes no network requests.

```bash
uv run pytest evals/tests -q
GEMINI_API_KEY=... uv run python -m zcap_evals --repeat 1
```

See [`../docs/evals.md`](../docs/evals.md) for the scenarios, safety boundary,
results format, and exact scope of the `agent-native` claim.

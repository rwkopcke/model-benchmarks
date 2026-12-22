# Pricing references

Frozen price lists used to compute *estimated* API costs. Estimates are never
billed costs. The format is specified in `docs/architecture.md`, "Pricing file
format". In summary:

- One file per price list: `<pricing_id>.json`. It is strict canonical JSON
  and immutable once any record references it.
- Prices are USD per million tokens, written as decimal strings (for example
  `"0.09"`): no exponent, at most 6 integer and 12 fractional digits.
- Each entry is keyed by adapter, requested model and routed provider.
  `cache_read` may be `null`, meaning no cache price is known. Cached tokens
  then make the estimate unavailable.
- Records cite a file as `"<pricing_id>@sha256:<hex of the file bytes>"`.
- To change a price, add a new file with a higher `version`. Never edit a
  referenced file.
- Prices are supplied or approved by the user from public provider pages.
  M6 creates no real price file. M8 freezes the files used in comparative
  trials.

## Illustrative example (NOT a frozen price list)

The values are the M2e observation for one model and provider. They are shown
only to illustrate the format and are not approved for use.

```json
{
  "currency": "USD",
  "entries": [
    {
      "adapter": "openrouter",
      "cache_read": null,
      "input": "0.09",
      "output": "0.30",
      "requested_model": "mistralai/mistral-small-3.2-24b-instruct",
      "routed_provider": "Parasail",
      "source_url": "https://openrouter.ai/mistralai/mistral-small-3.2-24b-instruct"
    }
  ],
  "pricing_id": "example-openrouter-v1",
  "record_type": "pricing_reference",
  "retrieved_at": "2026-12-17T00:00:00.000000Z",
  "schema_version": 1,
  "source_url": "https://openrouter.ai/models",
  "unit": "per_million_tokens",
  "version": 1
}
```

Check: 8 input and 2 output tokens give exactly 0.00000132 USD (the M2e
reported value).

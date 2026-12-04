# Credit costs in the `HTrJv` model catalog against the pre-submit quote (#1555)

**Date:** 2026-12-04 · **Cost:** $0 (balances unchanged on both accounts; 0 billed requests attempted) · **Host served:** `flow.google.com` · **Locale:** `en`
**Script:** [`scripts/dev/spike_1555_credit_price_mapping.py`](../../../scripts/dev/spike_1555_credit_price_mapping.py) · **Fixture:** [`tests/fixtures/flow_credit_quotes.json`](../../../tests/fixtures/flow_credit_quotes.json)

## Question

Does a field of Flow's model catalog (`HTrJv`, read without a browser) give the per-setting
credit quote that Flow shows in the settings pane before submit? The 2026-11-20 quote spike
([`2026-11-20-credit-quote-before-submit.md`](2026-11-20-credit-quote-before-submit.md))
observed integers in `HTrJv` but did not establish what they mean.

## Method

1. The raw `HTrJv` reply was read directly (`flow_wire.read_model_catalog`, no browser) on two
   accounts served `flow.google.com`, and once more from the browser during the DOM survey.
2. The survey opened an existing project, applied 23 video settings through
   `SettingsPaneMixin.apply_video_settings` and read the integer in
   `flow-credit-cost-label.settings-credit-cost` for each. It reuses the route guard of the
   2026-11-20 spike: every billed RPC (`YhhmEf`, `eb1hJf`, `MZZa6b`, `nprQif`, `fZytfe`,
   `ogiZ0b`) and every generation POST to `aisandbox-pa.googleapis.com` is aborted. No prompt
   is typed and nothing is submitted. Balances were read before and after.
3. Each selection was paired with the usage key it bills under and compared with that key's
   cost slot.

## Pre-registered readings

| Reading | Observed |
|---|---|
| Each quote equals the `x1` cost of the selection's usage key after dividing by the count, for at least one common tier per account (tiers 1 and 2 match every quote; the quotes do not identify an account's tier): the mapping holds. | **Yes: 23/23 selections on both accounts.** |
| A quote matches no tier, or an account's quotes share no common tier: the mapping fails for that account. | No. |
| An `x2` quote equals twice the `x1` quote. | Yes (Omni 1.2 8s 720p: 24 → 48; Veo 3.1 Lite: 10 → 20). |
| A selection could not be applied or showed no quote: unmeasured. | None. |
| The balance changed or a billed request was attempted: safety failure. | No (balances equal before and after; aborted list empty). |

## Where the cost lives

Each usage entry inside a family's usage list (`$[0][4][f][1][u]`) carries, at index 4, one
slot per tier:

```text
[[1, [[null, 12]]], [2, [[null, 12]]], [3, [[null, 12]]]]   # macaron_cookie_t2v_4s
[[1, [null, []]],   [2, [[null, 60]]], [3, [[null, 60]]]]   # macaron_cookie_t2v_15s
```

The integer is the credit cost of one output on that tier. `[tier, [null, []]]` marks a key
the tier is not offered: on tier 1 every Omni 1.2 key above 10 s carries it, which agrees with
no account tested being able to select more than 10 s.

The tier ids (1, 2, 3) are Flow's own; which plan each id stands for is not established. Both
accounts quoted the costs of tier 1 and tier 2, which agree on every measured key. Tier 3
differs on Veo 3.1 Lite (5 instead of 10) and Veo 3.1 Fast (not offered on the base key;
`_ultra` keys at 10), and is unmeasured: no account tested is on it.

## Observed matrix

Quote shown before submit (`x1`), identical on both accounts, beside the catalog cost on tiers 1 / 2 / 3.

| Selection | Usage key | Quote | Catalog cost (1 / 2 / 3) |
|---|---|---|---|
| Omni 1.2 Flash 3s 360p | `macaron_cookie_t2v_3s_360p` | 3 | 3 / 3 / 3 |
| Omni 1.2 Flash 4s 360p | `macaron_cookie_t2v_4s_360p` | 4 | 4 / 4 / 4 |
| Omni 1.2 Flash 6s 360p | `macaron_cookie_t2v_6s_360p` | 6 | 6 / 6 / 6 |
| Omni 1.2 Flash 8s 360p | `macaron_cookie_t2v_8s_360p` | 8 | 8 / 8 / 8 |
| Omni 1.2 Flash 10s 360p | `macaron_cookie_t2v_10s_360p` | 10 | 10 / 10 / 10 |
| Omni 1.2 Flash 3s 720p | `macaron_cookie_t2v_3s` | 9 | 9 / 9 / 9 |
| Omni 1.2 Flash 4s 720p | `macaron_cookie_t2v_4s` | 12 | 12 / 12 / 12 |
| Omni 1.2 Flash 6s 720p | `macaron_cookie_t2v_6s` | 18 | 18 / 18 / 18 |
| Omni 1.2 Flash 8s 720p | `macaron_cookie_t2v_8s` | 24 | 24 / 24 / 24 |
| Omni 1.2 Flash 10s 720p | `macaron_cookie_t2v_10s` | 30 | 30 / 30 / 30 |
| Omni 1.1 Flash 4s 360p | `abra_t2v_4s_360p` | 4 | 4 / 4 / 4 |
| Omni 1.1 Flash 6s 360p | `abra_t2v_6s_360p` | 5 | 5 / 5 / 5 |
| Omni 1.1 Flash 8s 360p | `abra_t2v_8s_360p` | 6 | 6 / 6 / 6 |
| Omni 1.1 Flash 10s 360p | `abra_t2v_10s_360p` | 7 | 7 / 7 / 7 |
| Omni 1.1 Flash 4s 720p | `abra_t2v_4s` | 7 | 7 / 7 / 7 |
| Omni 1.1 Flash 6s 720p | `abra_t2v_6s` | 10 | 10 / 10 / 10 |
| Omni 1.1 Flash 8s 720p | `abra_t2v_8s` | 12 | 12 / 12 / 12 |
| Omni 1.1 Flash 10s 720p | `abra_t2v_10s` | 15 | 15 / 15 / 15 |
| Veo 3.1 Lite (default) | `veo_3_1_t2v_lite` | 10 | 10 / 10 / 5 |
| Veo 3.1 Fast (default) | `veo_3_1_t2v_fast` | 20 | 20 / 20 / not offered |
| Veo 3.1 Quality (default) | `veo_3_1_t2v` | 100 | 100 / 100 / 100 |

The `x2` selections (Omni 1.2 Flash 8s 720p, Veo 3.1 Lite) quoted 48 and 20. The 2026-11-20
matrix (Omni 1.1 Flash 4/5/6 and Omni 1.2 Flash 4/6/8 credits at 4/6/8 s) matches the 360p
rows, and the debits measured on 2026-11-27 (4 credits for `macaron_cookie_t2v_4s_360p`, 10
for `veo_3_1_i2v_lite`) match the tier 1 / 2 costs of those keys.

Both accounts were served byte-identical catalogs, and the browser's own copy equalled the
direct read. The same reply also carries the retirement date 2026-12-07 for Omni 1.1 Flash,
Veo 3.1 Fast and Veo 3.1 Quality (2026-12-05 on 2026-11-19); that change belongs to the
retirement check, not to this spike.

## Verdict

The mapping holds: for every measured setting on two accounts, Flow's pre-submit quote is the
output count times the `HTrJv` cost of the setting's usage key on the account's tier. The
catalog therefore supports price-drift tracking with no extra Flow call. It does not tell
gflow which tier an account is on, so it cannot replace the quote read for `--max-credits`:
the cap keeps reading Flow's own quote.

## Consequences

- `api/model_catalog.py` parses the cost slot (`ModelFamily.costs`) and records the measured
  costs (`CREDIT_COSTS`). `classify_catalog` reports a changed cost as `Drift.PRICE`, which
  `gflow doctor` shows as `info` in `models.catalog_drift`.
- Unmeasured: tier 3, image-to-video, reference-to-video and extend keys, Omni durations other
  than 3/4/6/8/10 s, and accounts served `labs.google`.

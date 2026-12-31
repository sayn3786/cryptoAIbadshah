# Testnet shadow monitoring

Run `python3 -B scripts/read_scalp_ml.py` in the reviewed checkout. The client reads a dedicated mode-0600 credential under ~/.config/cryptostars/scalp-ml-read and uses HTTPS GET to the fixed production hostname without following redirects. Keep this file outside Git. Never supply the credential in query parameters, shell arguments or chat.

Only GET /api/hl/scalp/ml-monitor and GET /api/hl/scalp/chop-monitor accept the credential. Production must have SCALP_ML_READ_SHA256 set to the hex SHA-256 of the exact credential (mlread_ followed by 64 random hex characters). Rotate by generating a new local secret, replacing the production digest and redeploying. Remove the digest and redeploy to revoke. The original admin reports retain their access policy.

The report combines the four independent testnet studies and a limited list of confirmed Short entry identifiers from the bounded audit. Reads are sequential. Recheck mismatches after a scan before concluding an observation was lost. The baseline RF study may reach 50 first. Missing RF inputs prevent independent recomputation. An inaccessible or inactive report is not evidence of zero entries. The reader has no access to trading controls, account configuration or unrestricted history.

## RF40 and BTC fast reversal

The btc_fast result independently scores the frozen V1 features and checks the five stored closes, reversal and skip flags. It compares symbol, slot and placement time with the bounded audit and RF journal. Recheck mismatches after the current scan. Missing BTC evidence can disqualify a protected entry, audit history can expire and RF stops capturing at 50. A missing RF match then limits cross-checks but still allows recomputation from the BTC journal. Only complete comparisons use all 50 settled trades.

## CHOP

Run `python3 -B scripts/read_scalp_chop.py` to preview. Add `--update` to atomically refresh the existing local research journal. Optional `--recover` also reads the RF observation report to fill missing CHOP for matching entered Shorts. Neither call writes to the service. The journal uses the shared research-artifacts folder beside this checkout.

The CHOP projection contains up to 96 scans and 200 audit events. Missing history is unavailable, never zero. Gaps are intervals outside observed coverage. Setup keys use symbol, direction and signal close time. Only matched entry and exit events by coin, direction and slot contribute to closed net results. Missing CHOP stays separate. The monitoring reader checks the report-only flag and actual score, margin and expiry configuration.

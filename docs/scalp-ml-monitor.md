# Testnet shadow monitoring

Run `python3 -B scripts/read_scalp_ml.py` in the reviewed checkout. The client reads a dedicated mode-0600 credential under ~/.config/cryptostars/scalp-ml-read and uses HTTPS GET to the fixed production hostname without following redirects. Keep this file outside Git. Never supply the credential in query parameters, shell arguments or chat.

Only GET /api/hl/scalp/ml-monitor accepts the credential. Production must have SCALP_ML_READ_SHA256 set to the hex SHA-256 of the exact credential (mlread_ followed by 64 random hex characters). Rotate by generating a new local secret, replacing the production digest and redeploying. Remove the digest and redeploy to revoke. The original admin reports retain their access policy.

The report combines the three independent testnet studies and a limited list of confirmed Short entry identifiers from the bounded audit. Reads are sequential. Recheck mismatches after a scan before concluding an observation was lost. The baseline RF study may reach 50 first. Missing RF inputs prevent independent recomputation. An inaccessible or inactive report is not evidence of zero entries. The reader has no access to trading controls, account configuration or unrestricted history.

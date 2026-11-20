"""What the household finds useful, learned from its ratings of alerts (ADR-0033).

- `ratings`   one rating: useful or not, the reason, and what it says about the verdict
              (right or wrong), for answers given before and after "useful / not useful"
- `guard`     what a learned preference may never touch, and when it sends an alert to
              the digest instead (the only thing it may do)
- `memory`    the short list of examples per camera both judges hear
- `suggest`   a clear pattern becomes a proposed policy rule
- `apply`     the rule written into the config file, backed up, only on the household's tap
- `metrics`   useful rate by scenario, camera and time of day (/status, `vidette eval`)
"""

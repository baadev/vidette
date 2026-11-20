"""Off-site copies of the collected clips, encrypted here (ADR-0035, docs/archive.md).

    clips/<id>.* + frames/<id>/ + faces/<id>/ ─▶ tar ─▶ age (public key) ─▶ capped rate
        ─▶ <target>/<camera>/<YYYY-MM-DD>/<id>.tar.age ─▶ sha256 there == sha256 here
        ─▶ <dataset>/.vidette/archive.jsonl (what is copied and verified)

`vidette archive` (cli.py) and a worker inside `vidette serve` (worker.py) run the same
engine (engine.py): at night, at a capped rate, oldest clips first; then the target keeps
`keep_days` and this machine deletes the local clips older than `keep_local` that have a
verified copy and that nothing else keeps. Vacation mode (vidette.vacation) deletes
nothing and copies every hour.
"""

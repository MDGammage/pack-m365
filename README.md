# pack-m365

A jig pack: Power Automate flows generated from a donor, and the OneDrive file bridge a product uses to talk to them.

- `python/m365_pack/flows.py`: read a donor flow (actions, connector hosts, connection references), stage a new
  flow for `pac solution import`, edit a running flow in place (retry policy, percent-encoded Message-ID).
- `python/m365_pack/bridge.py`: rclone as a seam whose failures are values, a ledger of what was dropped, and
  `push` / `status` for op files and results.
- `python/m365_pack/ops.py`: op file names and bodies, checked before they are dropped.
- `bin/m365-flow`: `folder-id`, `retry`, `encode-id`, `status`.
- `skills/m365/SKILL.md`: the rules.

The code moved from PMA (`scripts/flow_gen.py`, `utils/m365_bridge.py`, `scripts/mail_move.py`,
`scripts/draft_attach.py`). `tests/reference/` holds their code, without comments, at the commit in
`SOURCE_COMMIT`, and the tests hold the pack's output equal to it on a made-up solution in `tests/fixtures/`.
PMA's builders for its own flows stay in PMA.

Test: `python3 -m unittest discover -s tests -t .` (Python 3.10+, standard library only).

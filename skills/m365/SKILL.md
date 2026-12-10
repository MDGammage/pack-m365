---
name: m365
description: How a product works with Microsoft 365 through Power Automate flows it owns, using pack-m365. Use when generating or editing a Power Automate flow, staging one for `pac solution import`, giving a running flow a retry policy, resolving a OneDrive trigger folder, or dropping op files on a OneDrive bridge and reading their results.
---

# Microsoft 365, with pack-m365

A product reaches Outlook, Planner, SharePoint Lists and Teams through Power Automate flows that its owner
runs. The product never holds a Graph token. It talks to the flows through files on OneDrive, which rclone
carries: an op file in a flow's outbox, one result file back in its inbox.

## Rules

- **Generate from a donor, never from memory.** Operation ids, connection references and the trigger's
  folder encoding come out of an exported flow that already runs on the tenant (`flows.donor_action`,
  `flows.host_of_action`, `flows.action_of`). A definition typed from memory fails on import in exactly the
  field nobody can see.
- **The donor tree is a record.** It is the product's own `pac solution export` + `unpack`. Never write to
  it: staging copies it. After an import, export again and copy the result in, so the record stays what runs.
- **A new flow imports dark.** `flows.stage_solution(..., only_new=True)` carries only the new flow and the
  connection references it uses, in Draft. Turning it on is a person's step.
- **A running flow is edited in place.** `flows.stage_in_place` keeps its WorkflowId and StateCode. Stage from
  a fresh export, diff the staged definition against it (it must differ only by the edit), then pack and
  import without `--publish-changes`, and export again to check.
- **Refuse an edit that changes nothing.** `with_retry_policy` and `with_encoded_message_id` raise on a name
  the flow lacks; an import that changed nothing looks like a fix.
- **One ConnectionRefs per flow.** Collect references action by action; two donors that bind one key to two
  connections are refused, never merged.
- **A bridge's failure is a value.** `bridge.Rclone` returns None or False for no binary, a dead token or a
  missing folder. Count it; do not raise. `bridge.push` stops at the first failed drop.
- **Check an op before it is dropped.** `ops.check_message_id`, `ops.message_op_name` (no Message-ID in the
  file name) and `ops.attach_op_name` refuse what the flow would refuse.
- **Nothing private goes in this repository.** It is public. Its donors and tests are made up. A product's
  donors, ids and mail stay in the product.

## Tools

- `bin/m365-flow folder-id REMOTE_PATH`: a OneDrive folder as a trigger's `folderId`.
- `bin/m365-flow retry STEM --actions A,B --donor-dir EXPORT --stage DIR`
- `bin/m365-flow encode-id STEM [--action Lookup] --donor-dir EXPORT --stage DIR`
- `bin/m365-flow status REMOTE_ROOT [--clear]`: what an outbox holds and what each result says.
- From Python: `m365_pack.flows`, `m365_pack.bridge` (`Rclone`, `Ledger`, `Op`, `push`, `status`),
  `m365_pack.ops`.

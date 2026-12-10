"""Power Automate flows from a donor, never from memory.

A flow definition written from memory fails on import in the field nobody can
see: a connector operation id, the trigger's folder encoding, a connection
reference. So everything here reads those out of an exported flow that already
runs on the tenant (a *donor*) and edits a copy. Nothing in this module types
an operation id.

The donors are a product's own unpacked solution (``pac solution export`` +
``pac solution unpack``). This module never writes to that tree: staging copies
it.

Moved from PMA's ``scripts/flow_gen.py`` (see tests/reference/SOURCE_COMMIT).
What PMA hard-wired is a parameter here: the donor folder, the solution folder,
the rclone binary. The builders of PMA's own flows stay in PMA.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

# The name of the action that looks a message up by its Message-ID, in the donor
# with_encoded_message_id edits by default.
DONOR_GRAPH_ACTION = "Lookup"

# How a Message-ID enters a Lookup's $filter. The donor doubles each quote for
# the OData literal and splices the rest in raw. Four characters a Message-ID
# may carry (RFC 5322 atext) break a query string raw: "#" ends the URI, so
# Graph gets an unterminated literal and answers 400, which no retry policy
# repeats; "&" starts another parameter; "+" reads as a space (Gmail IDs); "%"
# starts an escape. Each is sent percent-encoded, "%" first so the others'
# escapes are not escaped again. An ID with none of the four yields the donor's
# URI exactly.
DONOR_URI_ID = "replace(body('Parse_JSON')?['message_id'], '''', '''''')"
_PLUS_ONLY_URI_ID = f"replace({DONOR_URI_ID}, '+', '%2B')"     # an older form: encodes only '+'
URI_SAFE_ID = (f"replace(replace(replace(replace({DONOR_URI_ID}, '%', '%25'), "
               "'#', '%23'), '&', '%26'), '+', '%2B')")


def encode_lookup_uri(uri: str) -> str:
    """``uri`` with its spliced Message-ID percent-encoded as ``URI_SAFE_ID``.

    Idempotent: a URI already carrying ``URI_SAFE_ID`` comes back unchanged,
    so a builder may apply it to a donor that is already encoded. The older
    plus-only form is upgraded. A URI that does not splice the donor's
    quote-doubled ID exactly once is refused, never passed through raw."""
    if uri.count(URI_SAFE_ID) == 1:
        return uri
    if uri.count(_PLUS_ONLY_URI_ID) == 1:
        return uri.replace(_PLUS_ONLY_URI_ID, URI_SAFE_ID)
    if uri.count(DONOR_URI_ID) == 1:
        return uri.replace(DONOR_URI_ID, URI_SAFE_ID)
    raise ValueError("the Lookup no longer splices the Message-ID in a shape this can encode")


# A generated flow's WorkflowId is derived from its name, so a re-import
# UPDATES the same flow instead of minting a second copy of it.
WORKFLOW_ID_NAMESPACE = uuid.UUID("6f1d6e5a-9c1b-4f7a-9d2e-5a3b8c7d1e40")


def workflow_id_for(name: str) -> uuid.UUID:
    return uuid.uuid5(WORKFLOW_ID_NAMESPACE, name)


# ── the rclone seam (monkeypatched in tests) ─────────────────────────────────


def _rclone_lsjson(remote_dir: str, rclone: str = "rclone") -> list[dict]:
    out = subprocess.run(
        [rclone, "lsjson", "--dirs-only", remote_dir],
        capture_output=True, text=True, timeout=180, check=True,
    )
    return json.loads(out.stdout)


def resolve_folder_id(remote_path: str, *, rclone: str = "rclone") -> str:
    """A OneDrive folder's trigger folderId, from rclone's id for it.

    rclone joins drive and item with ``#``; the flow definition joins them
    with ``.``. Nothing else differs.
    """
    parent, _, leaf = remote_path.rstrip("/").rpartition("/")
    for entry in _rclone_lsjson(parent, rclone):
        if entry.get("Name") == leaf:
            rid = entry.get("ID") or ""
            if "#" not in rid:
                raise ValueError(f"rclone id for {remote_path} is not <drive>#<item>: {rid!r}")
            return rid.replace("#", ".")
    raise ValueError(f"{remote_path} not found — create it first (rclone mkdir)")


# ── donor reading: the only source of operation ids ──────────────────────────


def load_donor(donor_dir: Path | str, name: str) -> dict:
    """One exported flow definition, from a solution's ``Workflows`` folder."""
    return json.loads((Path(donor_dir) / name).read_text(encoding="utf-8-sig"))


def _find_action(actions: Any, predicate) -> dict | None:
    """Depth-first search for an action the predicate accepts."""
    if not isinstance(actions, dict):
        return None
    for value in actions.values():
        if not isinstance(value, dict):
            continue
        if predicate(value):
            return value
        for key in ("actions", "else", "default"):
            branch = value.get(key)
            if isinstance(branch, dict):
                found = _find_action(branch.get("actions") if "actions" in branch else branch, predicate)
                if found is not None:
                    return found
    return None


def _find_named(actions: Any, name: str) -> dict | None:
    """Depth-first search for an action by its name in the donor."""
    if not isinstance(actions, dict):
        return None
    for key, value in actions.items():
        if not isinstance(value, dict):
            continue
        if key == name:
            return value
        for branch_key in ("actions", "else", "default"):
            branch = value.get(branch_key)
            if isinstance(branch, dict):
                found = _find_named(branch.get("actions") if "actions" in branch else branch, name)
                if found is not None:
                    return found
    return None


def donor_action(donor: dict, action_name: str) -> dict:
    """A whole donor action by name, deep-copied.

    Cloning the action rather than building one keeps everything the tenant
    put on it that nobody thinks about — ``runtimeConfiguration`` (the 5000-item
    pagination policy, chunked transfer), ``authentication``, the shape of
    ``inputs`` — so a generated flow differs from a running one only where the
    spec says it should.
    """
    definition = donor["properties"]["definition"]
    for source in (definition.get("triggers"), definition.get("actions")):
        hit = _find_named(source, action_name)
        if hit is not None:
            return copy.deepcopy(hit)
    raise KeyError(f"no action named {action_name!r} in the donor")


def host_of_action(donor: dict, action_name: str) -> dict:
    """The verbatim ``inputs.host`` block of a named donor action.

    This is the donor rule's load-bearing function, and it addresses the
    donor by its own ACTION NAME rather than by an operation id: naming the
    operation would mean typing it here, which is the thing the rule
    forbids. Callers get apiId, connectionName and operationId exactly as
    the running flow carries them, so a tenant that renames an operation
    moves the generated flow with it.
    """
    host = (donor_action(donor, action_name).get("inputs") or {}).get("host")
    if not host:
        raise KeyError(f"donor action {action_name!r} has no connector host")
    return host


def action_of(donor: dict, action_type: str) -> dict:
    """A verbatim donor action of a built-in type (ParseJson, Query, If…)."""
    hit = _find_action(donor["properties"]["definition"].get("actions"),
                       lambda a: a.get("type") == action_type)
    if hit is None:
        raise KeyError(f"no {action_type!r} action in the donor")
    return copy.deepcopy(hit)


def connection_refs_from_donor(donor: dict) -> dict:
    """The donor's connection references in the shape a staged flow carries."""
    return {
        key: {
            "connectionName": ref["connection"]["connectionReferenceLogicalName"],
            "id": f"/providers/Microsoft.PowerApps/apis/{ref['api']['name']}",
        }
        for key, ref in donor["properties"]["connectionReferences"].items()
    }



class ConnectionRefs:
    """The connection references a generated flow USES, each taken from the
    donor the action carrying it was cloned from.

    A flow built from two donors cannot take either donor's whole table: both
    may bind the same key to different connections — the categorize donor's
    ``shared_onedriveforbusiness`` is one connection and the heartbeat's is
    another — and a merged dict would silently rebind whichever action lost.
    So references are collected action by action, and a key two donors bind
    differently is refused rather than guessed.
    """

    def __init__(self) -> None:
        self._refs: dict[str, dict] = {}

    def take(self, donor: dict, action: dict) -> dict:
        key = ((action.get("inputs") or {}).get("host") or {}).get("connectionName")
        if key:
            ref = connection_refs_from_donor(donor)[key]
            prior = self._refs.get(key)
            if prior is not None and prior != ref:
                raise ValueError(
                    f"connection {key!r} is bound to {prior['connectionName']} by one donor "
                    f"and {ref['connectionName']} by another"
                )
            self._refs[key] = ref
        return action

    def table(self) -> dict:
        return dict(self._refs)


def folder_label(remote_path: str) -> str:
    """'remote:A/bridge/x/outbox' -> '/A/bridge/x/outbox' (the picker's label)."""
    return "/" + remote_path.split(":", 1)[-1].strip("/")



_SIDECAR = """<?xml version="1.0" encoding="utf-8"?>
<Workflow WorkflowId="{{{wid}}}" Name="{name}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <JsonFileName>/Workflows/{stem}.json</JsonFileName>
  <Type>1</Type>
  <Subprocess>0</Subprocess>
  <Category>5</Category>
  <Mode>0</Mode>
  <Scope>4</Scope>
  <OnDemand>0</OnDemand>
  <TriggerOnCreate>0</TriggerOnCreate>
  <TriggerOnDelete>0</TriggerOnDelete>
  <AsyncAutodelete>0</AsyncAutodelete>
  <SyncWorkflowLogOnFailure>0</SyncWorkflowLogOnFailure>
  <StateCode>{state}</StateCode>
  <StatusCode>{status}</StatusCode>
  <RunAs>1</RunAs>
  <IsTransacted>1</IsTransacted>
  <IntroducedVersion>1.0.0.0</IntroducedVersion>
  <IsCustomizable>1</IsCustomizable>
  <BusinessProcessType>0</BusinessProcessType>
  <IsCustomProcessingStepAllowedForOtherPublishers>1</IsCustomProcessingStepAllowedForOtherPublishers>
  <ModernFlowType>0</ModernFlowType>
  <PrimaryEntity>none</PrimaryEntity>
  <LocalizedNames>
    <LocalizedName languagecode="1033" description="{name}" />
  </LocalizedNames>
</Workflow>
"""


def stage_solution(flow: dict, stage: Path, *, donor_dir: Path,
                   only_new: bool = False, activated: bool = False) -> dict:
    """Stage an importable solution carrying the generated flow.

    ``only_new`` packs **only** the new flow and the connection references it
    uses, under the SAME solution unique name. An unmanaged import is an
    upsert: components a package does not mention are left alone, so the
    running flows are never named and cannot be rebound. Without it the whole
    solution is staged, for the day every flow is regenerated.

    Either way the flow is staged with StateCode 0 (Draft): the import is
    dark, and turning it on stays a person's step. ``activated`` is for
    re-importing a flow already turned on: StateCode 1 / StatusCode 2, the
    sidecar a running flow exports with, so the update keeps it on. After an
    import a flow can take a quarter of an hour to pick up its first file.
    """
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(donor_dir, stage)

    name = flow["name"]
    wid = workflow_id_for(name)
    stem = f"{name.replace(' ', '')}-{str(wid).upper()}"

    workflow = {
        "properties": {
            "connectionReferences": {
                key: {
                    "runtimeSource": "embedded",
                    "connection": {"connectionReferenceLogicalName": ref["connectionName"]},
                    "api": {"name": ref["id"].rsplit("/", 1)[-1]},
                }
                for key, ref in flow["connection_references"].items()
            },
            "definition": flow["definition"],
            "templateName": None,
        },
        "schemaVersion": "1.0.0.0",
    }
    (stage / "Workflows" / f"{stem}.json").write_text(
        json.dumps(workflow, indent=2) + "\n", encoding="utf-8")
    (stage / "Workflows" / f"{stem}.json.data.xml").write_text(
        _SIDECAR.format(wid=wid, name=name, stem=stem, state=1 if activated else 0,
                        status=2 if activated else 1), encoding="utf-8")

    if only_new:
        for stale in (stage / "Workflows").iterdir():
            if not stale.name.startswith(stem):
                stale.unlink()
        kept = _keep_only_connection_references(
            stage / "Other" / "Customizations.xml",
            {ref["connectionName"] for ref in flow["connection_references"].values()},
        )
        _drop_root_components(stage / "Other" / "Solution.xml")
    else:
        kept = None

    added = _add_root_component(stage / "Other" / "Solution.xml", wid)
    return {"workflow_id": str(wid), "stem": stem, "root_component_added": added,
            "only_new": only_new, "connection_references_kept": kept,
            "activated": activated}


def _drop_root_components(solution_xml: Path) -> int:
    """Empty <RootComponents> so the package declares only what we add back.

    The solution's UniqueName is untouched: this still targets the same
    solution, it just carries one component instead of all of them.
    """
    text = solution_xml.read_text(encoding="utf-8-sig")
    entries = re.findall(r"[ \t]*<RootComponent\b[^>]*/>\n?", text)
    if not entries:
        return 0
    body = re.search(r"<RootComponents>.*?</RootComponents>", text, re.S)
    if body is None:
        raise ValueError("Solution.xml has no <RootComponents> to empty")
    text = text.replace(body.group(0), "<RootComponents>\n  </RootComponents>")
    solution_xml.write_text(text, encoding="utf-8")
    return len(entries)


def _keep_only_connection_references(customizations: Path, keep: set[str]) -> list[str]:
    """Drop the connection reference records the generated flow does not use."""
    text = customizations.read_text(encoding="utf-8-sig")
    kept: list[str] = []
    for block in re.findall(r"[ \t]*<connectionreference\b.*?</connectionreference>\n?",
                            text, re.S):
        name = re.search(r'connectionreferencelogicalname="([^"]+)"', block)
        if name and name.group(1) in keep:
            kept.append(name.group(1))
        else:
            text = text.replace(block, "")
    customizations.write_text(text, encoding="utf-8")
    return sorted(kept)


def _add_root_component(solution_xml: Path, wid: uuid.UUID) -> bool:
    """Declare the flow a member of the solution. Idempotent."""
    text = solution_xml.read_text(encoding="utf-8-sig")
    entry = f'<RootComponent type="29" id="{{{wid}}}" behavior="0" />'
    if str(wid) in text:
        return False
    marker = "</RootComponents>"
    if marker not in text:
        raise ValueError("Solution.xml has no <RootComponents> to extend")
    text = text.replace(marker, f"    {entry}\n  {marker}")
    solution_xml.write_text(text, encoding="utf-8")
    return True


# ── in-place edits to a flow already on the tenant ───────────────────────────

# Microsoft's own outages outlast Power Automate's default retries. During one
# (PMA, 2026-11-12) Graph answered 502 and an Outlook lookup on the default
# policy gave up after three attempts in 14 minutes, each hanging about 4.5
# minutes before the gateway timed out. This policy keeps an action trying for
# about six hours: ten retries, exponential from a minute apart, capped at an
# hour apart. A longer outage is the product's to handle, for example by
# dropping again a file the flow never consumed.
OUTAGE_RETRY_POLICY = {
    "type": "exponential",
    "count": 10,
    "interval": "PT1M",
    "minimumInterval": "PT1M",
    "maximumInterval": "PT1H",
}

# Only a call out of the flow takes a retry policy.
_RETRYABLE_TYPES = ("OpenApiConnection", "ApiConnection", "Http")


def with_retry_policy(workflow: dict, actions: list[str],
                      policy: dict = OUTAGE_RETRY_POLICY) -> dict:
    """A copy of an exported workflow with ``policy`` on each named action.

    A name the flow does not have, or an action that makes no call, is
    refused: an edit that silently missed its action would import as a no-op
    that looks like a fix.
    """
    out = copy.deepcopy(workflow)
    tree = out["properties"]["definition"]["actions"]
    for name in actions:
        action = _find_named(tree, name)
        if action is None:
            raise ValueError(f"the flow has no action named {name!r}")
        if action.get("type") not in _RETRYABLE_TYPES:
            raise ValueError(f"{name!r} is a {action.get('type')} action, "
                             f"which takes no retry policy")
        action.setdefault("inputs", {})["retryPolicy"] = dict(policy)
    return out


def with_encoded_message_id(workflow: dict, action: str = DONOR_GRAPH_ACTION) -> dict:
    """A copy of an exported workflow whose ``action`` sends its spliced
    Message-ID percent-encoded (``encode_lookup_uri``), for a running flow
    staged with ``stage_in_place``.

    A flow that already encodes it, a name the flow does not have, or an
    action that sends no Uri is refused: an edit that changed nothing would
    import as a no-op that looks like a fix.
    """
    out = copy.deepcopy(workflow)
    node = _find_named(out["properties"]["definition"]["actions"], action)
    if node is None:
        raise ValueError(f"the flow has no action named {action!r}")
    params = node.get("inputs", {}).get("parameters", {})
    uri = params.get("Uri")
    if not isinstance(uri, str):
        raise ValueError(f"{action!r} sends no Uri")
    if URI_SAFE_ID in uri:
        raise ValueError(f"{action!r} already sends the Message-ID percent-encoded")
    params["Uri"] = encode_lookup_uri(uri)
    return out


def stage_in_place(workflow: dict, stem: str, stage: Path, *,
                   donor_dir: Path) -> dict:
    """Stage an importable solution that replaces ONE running flow's definition.

    ``stage_solution`` derives a generated flow's WorkflowId from its name, so
    staging a hand-built flow through it would import a second copy. This
    keeps the flow's own exported sidecar instead: the same WorkflowId, so the
    import replaces the running definition in place, and the same StateCode,
    so a flow that was turned on stays on. The package is the only-new shape: that
    one flow and the connection references its definition names, under the
    same solution unique name, so no other running flow is named or rebound.

    Pass a FRESH export (``pac solution export`` + ``unpack``) as
    ``donor_dir`` whenever the committed record may have drifted from the
    tenant. Neither tree is written to: staging copies it.
    """
    sidecar_path = donor_dir / "Workflows" / f"{stem}.json.data.xml"
    if not sidecar_path.exists():
        raise ValueError(f"no exported sidecar for {stem} under {donor_dir}")
    sidecar = sidecar_path.read_text(encoding="utf-8-sig")
    wid_match = re.search(r'WorkflowId="\{([0-9a-fA-F-]{36})\}"', sidecar)
    if wid_match is None:
        raise ValueError(f"{sidecar_path.name} carries no WorkflowId")
    wid = uuid.UUID(wid_match.group(1))
    state_match = re.search(r"<StateCode>(\d+)</StateCode>", sidecar)

    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(donor_dir, stage)
    workflows = stage / "Workflows"
    for other in workflows.iterdir():
        if other.name not in (f"{stem}.json", f"{stem}.json.data.xml"):
            other.unlink()
    (workflows / f"{stem}.json").write_text(json.dumps(workflow, indent=2) + "\n",
                                            encoding="utf-8")

    names = {ref["connection"]["connectionReferenceLogicalName"]
             for ref in workflow["properties"].get("connectionReferences", {}).values()}
    kept = _keep_only_connection_references(stage / "Other" / "Customizations.xml", names)
    missing = sorted(names - set(kept))
    if missing:
        raise ValueError(f"the solution declares no connection reference {', '.join(missing)}")
    _drop_root_components(stage / "Other" / "Solution.xml")
    _add_root_component(stage / "Other" / "Solution.xml", wid)
    return {"workflow_id": str(wid), "stem": stem, "connection_references_kept": kept,
            "state_code": int(state_match.group(1)) if state_match else None}



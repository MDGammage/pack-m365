"""Code of PMA's scripts/flow_gen.py, with its comments and docstrings left out (see SOURCE_COMMIT)."""
from __future__ import annotations
import argparse
import copy
import json
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape
from typing import Any
REPO = Path(__file__).resolve().parent.parent
SOLUTION_DIR = REPO / 'flows' / 'solution' / 'PMA'
DONOR_DIR = SOLUTION_DIR / 'Workflows'
SPECS_DIR = REPO / 'flows' / 'specs'
CATEGORIZE_DONOR = 'PMAcategorizeemails-3CB9695A-67B3-F111-AAAC-000D3A3568A9.json'
PLANNER_DONOR = 'PMAplannerwriter-10B9695A-67B3-F111-AAAC-000D3A3568A9.json'
LIST_SNAPSHOT_DONOR = 'PMAListsnapshot-3EB9695A-67B3-F111-AAAC-000D3A3568A9.json'
HEARTBEAT_DONOR = 'PMAheartbeatalarm-0FB9695A-67B3-F111-AAAC-000D3A3568A9.json'
APPROVALS_SEED_DONOR = 'PMAapprovalsseed-AEE4B50D-73B4-F111-AAAC-000D3A3568A9.json'
LIST_WRITER_DONOR = 'PMAListWriter-44B9695A-67B3-F111-AAAC-000D3A3568A9.json'
DONOR_GRAPH_ACTION = 'Lookup'
DONOR_TEAMS_POST = 'Post_message_in_a_chat_or_channel'
DONOR_APPROVAL_CREATE = 'Create_an_approval'
DONOR_APPROVAL_WAIT = 'Wait_for_an_approval'
DONOR_WRITE_FILE = 'Create_file_Equipment'
DONOR_SCOPE = 'Equipment'
DONOR_FIELDS = 'Fields_Equipment'
DONOR_ITEMS = 'Get_items_Equipment'
DONOR_URI_ID = "replace(body('Parse_JSON')?['message_id'], '''', '''''')"
_PLUS_ONLY_URI_ID = f"replace({DONOR_URI_ID}, '+', '%2B')"
URI_SAFE_ID = f"replace(replace(replace(replace({DONOR_URI_ID}, '%', '%25'), '#', '%23'), '&', '%26'), '+', '%2B')"

def encode_lookup_uri(uri: str) -> str:
    if uri.count(URI_SAFE_ID) == 1:
        return uri
    if uri.count(_PLUS_ONLY_URI_ID) == 1:
        return uri.replace(_PLUS_ONLY_URI_ID, URI_SAFE_ID)
    if uri.count(DONOR_URI_ID) == 1:
        return uri.replace(DONOR_URI_ID, URI_SAFE_ID)
    raise ValueError('the Lookup no longer splices the Message-ID in a shape this can encode')
DONOR_FILE = 'Create_file_Equipment'
DONOR_LIST_TITLE = 'Equipment'
DONOR_LIST_KEY = 'equipment'
REPLIES_OUTBOX = 'utonedrive:PMA/bridge/replies/outbox'
REPLIES_OUTBOX_LABEL = '/PMA/bridge/replies/outbox'
DIGEST_OUTBOX = 'utonedrive:PMA/bridge/digest/outbox'
APPROVALS_OUTBOX = 'utonedrive:PMA/bridge/approvals/outbox'
WORKFLOW_ID_NAMESPACE = uuid.UUID('6f1d6e5a-9c1b-4f7a-9d2e-5a3b8c7d1e40')

def workflow_id_for(name: str) -> uuid.UUID:
    return uuid.uuid5(WORKFLOW_ID_NAMESPACE, name)

def _rclone_lsjson(remote_dir: str) -> list[dict]:
    out = subprocess.run(['rclone', 'lsjson', '--dirs-only', remote_dir], capture_output=True, text=True, timeout=180, check=True)
    return json.loads(out.stdout)

def resolve_folder_id(remote_path: str) -> str:
    parent, _, leaf = remote_path.rstrip('/').rpartition('/')
    for entry in _rclone_lsjson(parent):
        if entry.get('Name') == leaf:
            rid = entry.get('ID') or ''
            if '#' not in rid:
                raise ValueError(f'rclone id for {remote_path} is not <drive>#<item>: {rid!r}')
            return rid.replace('#', '.')
    raise ValueError(f'{remote_path} not found — create it first (rclone mkdir)')

def load_donor(name: str) -> dict:
    return json.loads((DONOR_DIR / name).read_text(encoding='utf-8-sig'))

def _find_action(actions: Any, predicate) -> dict | None:
    if not isinstance(actions, dict):
        return None
    for value in actions.values():
        if not isinstance(value, dict):
            continue
        if predicate(value):
            return value
        for key in ('actions', 'else', 'default'):
            branch = value.get(key)
            if isinstance(branch, dict):
                found = _find_action(branch.get('actions') if 'actions' in branch else branch, predicate)
                if found is not None:
                    return found
    return None

def _find_named(actions: Any, name: str) -> dict | None:
    if not isinstance(actions, dict):
        return None
    for key, value in actions.items():
        if not isinstance(value, dict):
            continue
        if key == name:
            return value
        for branch_key in ('actions', 'else', 'default'):
            branch = value.get(branch_key)
            if isinstance(branch, dict):
                found = _find_named(branch.get('actions') if 'actions' in branch else branch, name)
                if found is not None:
                    return found
    return None

def donor_action(donor: dict, action_name: str) -> dict:
    definition = donor['properties']['definition']
    for source in (definition.get('triggers'), definition.get('actions')):
        hit = _find_named(source, action_name)
        if hit is not None:
            return copy.deepcopy(hit)
    raise KeyError(f'no action named {action_name!r} in the donor')

def host_of_action(donor: dict, action_name: str) -> dict:
    host = (donor_action(donor, action_name).get('inputs') or {}).get('host')
    if not host:
        raise KeyError(f'donor action {action_name!r} has no connector host')
    return host

def action_of(donor: dict, action_type: str) -> dict:
    hit = _find_action(donor['properties']['definition'].get('actions'), lambda a: a.get('type') == action_type)
    if hit is None:
        raise KeyError(f'no {action_type!r} action in the donor')
    return copy.deepcopy(hit)

def connection_refs_from_donor(donor: dict) -> dict:
    return {key: {'connectionName': ref['connection']['connectionReferenceLogicalName'], 'id': f"/providers/Microsoft.PowerApps/apis/{ref['api']['name']}"} for key, ref in donor['properties']['connectionReferences'].items()}
REPLY_OWED_SCHEMA = {'type': 'object', 'properties': {'schema': {'type': ['string', 'null']}, 'op': {'type': 'string'}, 'message_id': {'type': 'string'}, 'category': {'type': 'string'}, 'prefix': {'type': ['string', 'null']}, 'communication_id': {'type': ['integer', 'null']}, 'action_item_id': {'type': ['integer', 'null']}, 'subject_hint': {'type': ['string', 'null']}, 'queued_at': {'type': ['string', 'null']}}, 'required': ['op', 'message_id', 'category']}
_UNION_BODY = '@{json(concat(\'{"categories":\', string(union(coalesce(first(body(\'Lookup\')?[\'value\'])?[\'categories\'], json(\'[]\')), createArray(body(\'Parse_JSON\')?[\'category\']))), \'}\'))}'
_REMAINDER_BODY = '@{json(concat(\'{"categories":\', string(body(\'Remaining_categories\')), \'}\'))}'
_PATCH_URI = "@concat('https://graph.microsoft.com/v1.0/me/messages/', first(body('Lookup')?['value'])?['id'])"

def _graph_patch(donor: dict, body: str) -> dict:
    return {'type': 'OpenApiConnection', 'inputs': {'parameters': {'Uri': _PATCH_URI, 'Method': 'PATCH', 'ContentType': 'application/json', 'Body': body}, 'host': host_of_action(donor, DONOR_GRAPH_ACTION), 'authentication': "@parameters('$authentication')"}}

def build_reply_owed(donor: dict, planner_donor: dict, folder_id: str) -> dict:
    out = copy.deepcopy(donor)
    definition = out['properties']['definition']
    trigger = definition['triggers']['When_a_file_is_created']
    trigger['inputs']['parameters']['folderId'] = folder_id
    trigger['metadata'] = {folder_id: REPLIES_OUTBOX_LABEL}
    scope = definition['actions']['Scope']['actions']
    scope['Parse_JSON']['inputs']['schema'] = copy.deepcopy(REPLY_OWED_SCHEMA)
    lookup_params = scope[DONOR_GRAPH_ACTION]['inputs']['parameters']
    lookup_params['Uri'] = encode_lookup_uri(lookup_params['Uri'])
    found = scope['Condition']
    query = action_of(planner_donor, 'Query')
    query['inputs'] = {'from': "@coalesce(first(body('Lookup')?['value'])?['categories'], json('[]'))", 'where': "@not(equals(item(), body('Parse_JSON')?['category']))"}
    query.pop('runAfter', None)
    remove = _graph_patch(donor, _REMAINDER_BODY)
    remove['runAfter'] = {'Remaining_categories': ['Succeeded']}
    found['actions'] = {'Is_a_flag': {'type': 'If', 'expression': {'and': [{'equals': ["@body('Parse_JSON')?['op']", 'reply_owed']}]}, 'actions': {'Apply_the_chip': _graph_patch(donor, _UNION_BODY)}, 'else': {'actions': {'Remaining_categories': query, 'Remove_the_chip': remove}}}}
    scope['Delete_file']['runAfter'] = {'Condition': ['Succeeded']}
    return {'name': 'PMA reply owed', 'state': 'Stopped', 'connection_references': connection_refs_from_donor(out), 'definition': definition}

def _reply_owed_from_spec(spec: dict) -> dict:
    folder_id = spec.get('folder_id') or resolve_folder_id(spec.get('outbox', REPLIES_OUTBOX))
    flow = build_reply_owed(load_donor(CATEGORIZE_DONOR), load_donor(PLANNER_DONOR), folder_id)
    if spec.get('display_name'):
        flow['name'] = spec['display_name']
    return flow
DIGEST_SCHEMA_TAG = 'pma-digest/v1'
DIGEST_SCHEMA = {'type': 'object', 'properties': {'schema': {'type': ['string', 'null']}, 'op': {'type': 'string'}, 'local_date': {'type': ['string', 'null']}, 'gathered_at': {'type': ['string', 'null']}, 'html': {'type': 'string'}, 'queued_at': {'type': ['string', 'null']}}, 'required': ['op', 'html']}

class ConnectionRefs:

    def __init__(self) -> None:
        self._refs: dict[str, dict] = {}

    def take(self, donor: dict, action: dict) -> dict:
        key = ((action.get('inputs') or {}).get('host') or {}).get('connectionName')
        if key:
            ref = connection_refs_from_donor(donor)[key]
            prior = self._refs.get(key)
            if prior is not None and prior != ref:
                raise ValueError(f"connection {key!r} is bound to {prior['connectionName']} by one donor and {ref['connectionName']} by another")
            self._refs[key] = ref
        return action

    def table(self) -> dict:
        return dict(self._refs)

def _folder_label(remote_path: str) -> str:
    return '/' + remote_path.split(':', 1)[-1].strip('/')

def build_teams_digest(categorize: dict, heartbeat: dict, folder_id: str, *, outbox: str=DIGEST_OUTBOX, display_name: str='PMA digest') -> dict:
    refs = ConnectionRefs()
    trigger = refs.take(categorize, donor_action(categorize, 'When_a_file_is_created'))
    trigger['inputs']['parameters']['folderId'] = folder_id
    trigger['metadata'] = {folder_id: _folder_label(outbox)}
    get = refs.take(categorize, donor_action(categorize, 'Get_file_content'))
    get.pop('runAfter', None)
    parse = donor_action(categorize, 'Parse_JSON')
    parse['inputs']['schema'] = copy.deepcopy(DIGEST_SCHEMA)
    parse['runAfter'] = {'Get_file_content': ['Succeeded']}
    post = refs.take(heartbeat, donor_action(heartbeat, DONOR_TEAMS_POST))
    post['inputs']['parameters']['body/messageBody'] = "@{body('Parse_JSON')?['html']}"
    post.pop('runAfter', None)
    guard = {'type': 'If', 'expression': {'and': [{'equals': ["@body('Parse_JSON')?['schema']", DIGEST_SCHEMA_TAG]}]}, 'actions': {DONOR_TEAMS_POST: post}, 'else': {'actions': {}}, 'runAfter': {'Parse_JSON': ['Succeeded']}}
    delete = refs.take(categorize, donor_action(categorize, 'Delete_file'))
    delete['runAfter'] = {'Is_a_digest': ['Succeeded']}
    scope = donor_action(categorize, 'Scope')
    scope['actions'] = {'Get_file_content': get, 'Parse_JSON': parse, 'Is_a_digest': guard, 'Delete_file': delete}
    definition = copy.deepcopy(categorize['properties']['definition'])
    definition['triggers'] = {'When_a_file_is_created': trigger}
    definition['actions'] = {'Scope': scope}
    return {'name': display_name, 'state': 'Stopped', 'connection_references': refs.table(), 'definition': definition}

def _teams_digest_from_spec(spec: dict) -> dict:
    outbox = spec.get('outbox', DIGEST_OUTBOX)
    folder_id = spec.get('folder_id') or resolve_folder_id(outbox)
    return build_teams_digest(load_donor(CATEGORIZE_DONOR), load_donor(HEARTBEAT_DONOR), folder_id, outbox=outbox, display_name=spec.get('display_name') or 'PMA digest')
APPROVAL_SCHEMA_TAG = 'pma-approval/v1'
APPROVAL_SCHEMA = {'type': 'object', 'properties': {'schema': {'type': ['string', 'null']}, 'op': {'type': 'string'}, 'op_id': {'type': 'string'}, 'title': {'type': 'string'}, 'details': {'type': 'string'}, 'responses': {'type': 'array', 'items': {'type': 'string'}}, 'notify': {'type': 'boolean'}, 'queued_at': {'type': ['string', 'null']}}, 'required': ['op', 'op_id', 'title', 'details', 'responses']}
_OP_ID = "body('Parse_JSON')?['op_id']"
_OPENED_BODY = '@concat(\'{"opened": {"op_id": "\', ' + _OP_ID + ', \'", "approval": \', string(outputs(\'Create_an_approval\')?[\'body\']), \'}}\')'
_RESULT_BODY = '@concat(\'{"result": {"op_id": "\', ' + _OP_ID + ', \'", "raw": \', string(outputs(\'Wait_for_an_approval\')?[\'body\']), \'}}\')'
_ERROR_ID = f"coalesce({_OP_ID}, 'unknown')"
_ERROR_BODY = '@concat(\'{"error": {"op_id": "\', ' + _ERROR_ID + ', \'", "at": "\', utcNow(), \'"}}\')'

def _write_file(list_donor: dict, file_conn: str, *, folder: str, name: str, body: str) -> dict:
    action = donor_action(list_donor, DONOR_WRITE_FILE)
    action.pop('runAfter', None)
    action['inputs']['parameters'] = {'folderPath': folder, 'name': name, 'body': body}
    action['inputs']['host']['connectionName'] = file_conn
    return action

def build_approvals(categorize: dict, seed: dict, list_donor: dict, folder_id: str, *, outbox: str=APPROVALS_OUTBOX, inbox: str='/PMA/bridge/approvals/inbox', display_name: str='PMA approvals') -> dict:
    refs = ConnectionRefs()
    trigger = refs.take(categorize, donor_action(categorize, 'When_a_file_is_created'))
    trigger['inputs']['parameters']['folderId'] = folder_id
    trigger['metadata'] = {folder_id: _folder_label(outbox)}
    get = refs.take(categorize, donor_action(categorize, 'Get_file_content'))
    get.pop('runAfter', None)
    file_conn = host_of_action(categorize, 'Get_file_content')['connectionName']
    parse = donor_action(categorize, 'Parse_JSON')
    parse['inputs']['schema'] = copy.deepcopy(APPROVAL_SCHEMA)
    parse['runAfter'] = {'Get_file_content': ['Succeeded']}
    ask = refs.take(seed, donor_action(seed, DONOR_APPROVAL_CREATE))
    ask.pop('runAfter', None)
    ask['inputs']['parameters'].update({'ApprovalCreationInput/title': "@body('Parse_JSON')?['title']", 'ApprovalCreationInput/details': "@body('Parse_JSON')?['details']", 'ApprovalCreationInput/responseOptions': "@body('Parse_JSON')?['responses']", 'ApprovalCreationInput/enableNotifications': "@body('Parse_JSON')?['notify']"})
    ask['inputs']['authentication'] = "@parameters('$authentication')"
    opened = refs.take(categorize, _write_file(list_donor, file_conn, folder=inbox, name=f"@concat('approval_opened_', {_OP_ID}, '.json')", body=_OPENED_BODY))
    opened['runAfter'] = {DONOR_APPROVAL_CREATE: ['Succeeded']}
    delete = refs.take(categorize, donor_action(categorize, 'Delete_file'))
    delete['runAfter'] = {'Acknowledge_the_card': ['Succeeded']}
    wait = refs.take(seed, donor_action(seed, DONOR_APPROVAL_WAIT))
    wait['runAfter'] = {'Delete_file': ['Succeeded']}
    wait['inputs']['authentication'] = "@parameters('$authentication')"
    answered = refs.take(categorize, _write_file(list_donor, file_conn, folder=inbox, name=f"@concat('approval_result_', {_OP_ID}, '.json')", body=_RESULT_BODY))
    answered['runAfter'] = {DONOR_APPROVAL_WAIT: ['Succeeded']}
    guard = {'type': 'If', 'expression': {'and': [{'equals': ["@body('Parse_JSON')?['schema']", APPROVAL_SCHEMA_TAG]}]}, 'actions': {DONOR_APPROVAL_CREATE: ask, 'Acknowledge_the_card': opened, 'Delete_file': delete, DONOR_APPROVAL_WAIT: wait, 'Record_the_answer': answered}, 'else': {'actions': {}}, 'runAfter': {'Parse_JSON': ['Succeeded']}}
    scope = donor_action(categorize, 'Scope')
    scope['actions'] = {'Get_file_content': get, 'Parse_JSON': parse, 'Is_an_approval': guard}
    failure = refs.take(categorize, _write_file(list_donor, file_conn, folder=inbox, name=f"@concat('flowerr_', {_ERROR_ID}, '.json')", body=_ERROR_BODY))
    failure['runAfter'] = {'Scope': ['Failed', 'TimedOut']}
    definition = copy.deepcopy(categorize['properties']['definition'])
    definition['triggers'] = {'When_a_file_is_created': trigger}
    definition['actions'] = {'Scope': scope, 'Report_a_failure': failure}
    return {'name': display_name, 'state': 'Stopped', 'connection_references': refs.table(), 'definition': definition}

def _approvals_from_spec(spec: dict) -> dict:
    outbox = spec.get('outbox', APPROVALS_OUTBOX)
    folder_id = spec.get('folder_id') or resolve_folder_id(outbox)
    return build_approvals(load_donor(CATEGORIZE_DONOR), load_donor(APPROVALS_SEED_DONOR), load_donor(LIST_SNAPSHOT_DONOR), folder_id, outbox=outbox, inbox=spec.get('inbox', '/PMA/bridge/approvals/inbox'), display_name=spec.get('display_name') or 'PMA approvals')
DRAFT_ATTACH_OUTBOX = 'utonedrive:PMA/bridge/drafts/outbox'
DRAFT_ATTACH_INBOX = '/PMA/bridge/drafts/inbox'
DRAFT_ATTACH_SEPARATOR = '~~'
_DA_FILE_NAME = "triggerOutputs()?['headers/x-ms-file-name']"
_DA_TARGET = "outputs('Target_address')"
_DA_ATTACHMENT = "outputs('Attachment_name')"
_DA_DRAFT_ID = "first(body('Find_the_draft'))?['id']"
_DA_DRAFTS_URI = 'https://graph.microsoft.com/v1.0/me/mailFolders/drafts/messages?$select=id,toRecipients&$top=100'
_DA_ATTACHMENTS_URI = "@concat('https://graph.microsoft.com/v1.0/me/messages/', " + _DA_DRAFT_ID + ", '/attachments?$select=name&$top=200')"
_DA_POST_URI = "@concat('https://graph.microsoft.com/v1.0/me/messages/', " + _DA_DRAFT_ID + ", '/attachments')"
_DA_BODY = '@{json(concat(\'{"@odata.type":"#microsoft.graph.fileAttachment","name":"\', ' + _DA_ATTACHMENT + ', \'","contentType":"application/pdf","contentBytes":"\', body(\'Get_file_content\')?[\'$content\'], \'"}\'))}'
_DA_RESULT_NAME = f"@concat('result_', {_DA_FILE_NAME}, '_', utcNow('yyyyMMddHHmmss'), '.json')"
_DA_ERROR_NAME = f"@concat('flowerr_', coalesce({_DA_FILE_NAME}, 'unknown'), '_', utcNow('yyyyMMddHHmmss'), '.json')"
_DA_ERROR_BODY = f"""@concat('{{"error": {{"file": "', coalesce({_DA_FILE_NAME}, 'unknown'), '", "at": "', utcNow(), '"}}}}')"""

def _da_result_body(outcome: str) -> str:
    return f'''@concat('{{"to": "', {_DA_TARGET}, '", "attachment": "', {_DA_ATTACHMENT}, '", "outcome": "{outcome}", "at": "', utcNow(), '"}}')'''

def _graph_post(donor: dict, uri: str, body: str) -> dict:
    return {'type': 'OpenApiConnection', 'inputs': {'parameters': {'Uri': uri, 'Method': 'POST', 'ContentType': 'application/json', 'Body': body}, 'host': host_of_action(donor, DONOR_GRAPH_ACTION), 'authentication': "@parameters('$authentication')", 'retryPolicy': {'type': 'none'}}}

def build_draft_attach(categorize: dict, planner: dict, list_donor: dict, folder_id: str, *, outbox: str=DRAFT_ATTACH_OUTBOX, inbox: str=DRAFT_ATTACH_INBOX, display_name: str='PMA attach to drafts') -> dict:
    refs = ConnectionRefs()
    trigger = refs.take(categorize, donor_action(categorize, 'When_a_file_is_created'))
    trigger['inputs']['parameters']['folderId'] = folder_id
    trigger['metadata'] = {folder_id: _folder_label(outbox)}
    trigger['runtimeConfiguration'] = {'concurrency': {'runs': 1}}
    file_conn = host_of_action(categorize, 'Get_file_content')['connectionName']
    get = refs.take(categorize, donor_action(categorize, 'Get_file_content'))
    get.pop('runAfter', None)

    def result(outcome: str) -> dict:
        return refs.take(categorize, _write_file(list_donor, file_conn, folder=inbox, name=_DA_RESULT_NAME, body=_da_result_body(outcome)))

    def read(uri: str) -> dict:
        action = refs.take(categorize, donor_action(categorize, DONOR_GRAPH_ACTION))
        action.pop('runAfter', None)
        action['inputs']['parameters']['Uri'] = uri
        return action

    def match(source: str, where: str) -> dict:
        query = action_of(planner, 'Query')
        query['inputs'] = {'from': source, 'where': where}
        query.pop('runAfter', None)
        return query
    list_drafts = read(_DA_DRAFTS_URI)
    find = match("@body('List_drafts')?['value']", f"@equals(toLower(coalesce(first(item()?['toRecipients'])?['emailAddress']?['address'], '')), toLower({_DA_TARGET}))")
    find['runAfter'] = {'List_drafts': ['Succeeded']}
    list_attachments = read(_DA_ATTACHMENTS_URI)
    already = match("@body('List_attachments')?['value']", f"@equals(item()?['name'], {_DA_ATTACHMENT})")
    already['runAfter'] = {'List_attachments': ['Succeeded']}
    attach = refs.take(categorize, _graph_post(categorize, _DA_POST_URI, _DA_BODY))
    recorded = result('attached')
    recorded['runAfter'] = {'Attach_the_file': ['Succeeded']}
    not_yet = {'type': 'If', 'expression': {'and': [{'equals': ["@length(body('Already_attached'))", 0]}]}, 'actions': {'Attach_the_file': attach, 'Record_attached': recorded}, 'else': {'actions': {'Record_already_attached': result('already_attached')}}, 'runAfter': {'Already_attached': ['Succeeded']}}
    one_draft = {'type': 'If', 'expression': {'and': [{'equals': ["@length(body('Find_the_draft'))", 1]}]}, 'actions': {'List_attachments': list_attachments, 'Already_attached': already, 'Not_yet_attached': not_yet}, 'else': {'actions': {'Record_no_unique_draft': result('no_unique_draft')}}, 'runAfter': {'Find_the_draft': ['Succeeded']}}
    guard = {'type': 'If', 'expression': {'and': [{'equals': [f"@length(split({_DA_FILE_NAME}, '{DRAFT_ATTACH_SEPARATOR}'))", 2]}, {'endsWith': [f'@toLower({_DA_ATTACHMENT})', '.pdf']}, {'not': {'contains': [f'@{_DA_ATTACHMENT}', '"']}}, {'not': {'equals': [f'@{_DA_TARGET}', '']}}]}, 'actions': {'List_drafts': list_drafts, 'Find_the_draft': find, 'One_draft': one_draft}, 'else': {'actions': {'Record_a_refused_name': result('refused_name')}}, 'runAfter': {'Attachment_name': ['Succeeded']}}
    target = {'type': 'Compose', 'runAfter': {'Get_file_content': ['Succeeded']}, 'inputs': f"@first(split({_DA_FILE_NAME}, '{DRAFT_ATTACH_SEPARATOR}'))"}
    name = {'type': 'Compose', 'runAfter': {'Target_address': ['Succeeded']}, 'inputs': f"@last(split({_DA_FILE_NAME}, '{DRAFT_ATTACH_SEPARATOR}'))"}
    delete = refs.take(categorize, donor_action(categorize, 'Delete_file'))
    delete['runAfter'] = {'Is_an_attachment': ['Succeeded']}
    scope = donor_action(categorize, 'Scope')
    scope['actions'] = {'Get_file_content': get, 'Target_address': target, 'Attachment_name': name, 'Is_an_attachment': guard, 'Delete_file': delete}
    failure = refs.take(categorize, _write_file(list_donor, file_conn, folder=inbox, name=_DA_ERROR_NAME, body=_DA_ERROR_BODY))
    failure['runAfter'] = {'Scope': ['Failed', 'TimedOut']}
    definition = copy.deepcopy(categorize['properties']['definition'])
    definition['triggers'] = {'When_a_file_is_created': trigger}
    definition['actions'] = {'Scope': scope, 'Report_a_failure': failure}
    return {'name': display_name, 'state': 'Stopped', 'connection_references': refs.table(), 'definition': definition}

def _draft_attach_from_spec(spec: dict) -> dict:
    outbox = spec.get('outbox', DRAFT_ATTACH_OUTBOX)
    folder_id = spec.get('folder_id') or resolve_folder_id(outbox)
    return build_draft_attach(load_donor(CATEGORIZE_DONOR), load_donor(PLANNER_DONOR), load_donor(LIST_SNAPSHOT_DONOR), folder_id, outbox=outbox, inbox=spec.get('inbox', DRAFT_ATTACH_INBOX), display_name=spec.get('display_name') or 'PMA attach to drafts')
MAIL_MOVE_OUTBOX = 'utonedrive:PMA/bridge/moves/outbox'
MAIL_MOVE_INBOX = '/PMA/bridge/moves/inbox'
MAIL_MOVE_SCHEMA_TAG = 'pma-mail-move/v1'
MAIL_MOVE_SCHEMA = {'type': 'object', 'properties': {'schema': {'type': ['string', 'null']}, 'message_id': {'type': 'string'}, 'subject_hint': {'type': ['string', 'null']}, 'queued_at': {'type': ['string', 'null']}}, 'required': ['schema', 'message_id']}
_FOLDER_ID = re.compile('^[A-Za-z0-9+/=_-]{20,}$')
_MM_FILE_NAME = "triggerOutputs()?['headers/x-ms-file-name']"
_MM_MESSAGE_ID = "body('Parse_JSON')?['message_id']"
_MM_MOVE_URI = "@concat('https://graph.microsoft.com/v1.0/me/messages/', first(body('Lookup')?['value'])?['id'], '/move')"
_MM_RESULT_NAME = f"@concat('result_', {_MM_FILE_NAME}, '_', utcNow('yyyyMMddHHmmss'), '.json')"
_MM_ERROR_NAME = f"@concat('flowerr_', coalesce({_MM_FILE_NAME}, 'unknown'), '_', utcNow('yyyyMMddHHmmss'), '.json')"
_MM_ERROR_BODY = f"""@concat('{{"error": {{"file": "', coalesce({_MM_FILE_NAME}, 'unknown'), '", "at": "', utcNow(), '"}}}}')"""

def _mm_result_body(outcome: str, *, hits: bool=False) -> str:
    middle = f"""'", "outcome": "{outcome}", "hits": ', string(length(body('Lookup')?['value'])), ', "at": "', utcNow(), '"}}'""" if hits else f"""'", "outcome": "{outcome}", "at": "', utcNow(), '"}}'"""
    return f"""@concat('{{"message_id": "', coalesce({_MM_MESSAGE_ID}, ''), {middle})"""

def build_mail_move(categorize: dict, list_donor: dict, folder_id: str, *, destination_id: str, outbox: str=MAIL_MOVE_OUTBOX, inbox: str=MAIL_MOVE_INBOX, display_name: str='PMA move to MCS Quotes') -> dict:
    if not _FOLDER_ID.match(destination_id):
        raise ValueError(f'not a Graph folder id: {destination_id!r}')
    refs = ConnectionRefs()
    trigger = refs.take(categorize, donor_action(categorize, 'When_a_file_is_created'))
    trigger['inputs']['parameters']['folderId'] = folder_id
    trigger['metadata'] = {folder_id: _folder_label(outbox)}
    trigger['runtimeConfiguration'] = {'concurrency': {'runs': 1}}
    file_conn = host_of_action(categorize, 'Get_file_content')['connectionName']
    get = refs.take(categorize, donor_action(categorize, 'Get_file_content'))
    get.pop('runAfter', None)
    parse = donor_action(categorize, 'Parse_JSON')
    parse['inputs']['schema'] = copy.deepcopy(MAIL_MOVE_SCHEMA)
    parse['runAfter'] = {'Get_file_content': ['Succeeded']}
    lookup = refs.take(categorize, donor_action(categorize, DONOR_GRAPH_ACTION))
    lookup.pop('runAfter', None)
    uri = lookup['inputs']['parameters']['Uri']
    scoped = uri.replace('/me/messages?', '/me/mailFolders/inbox/messages?').replace('&$select=id,internetMessageId,categories', '&$select=id,internetMessageId')
    try:
        scoped = encode_lookup_uri(scoped)
    except ValueError:
        scoped = ''
    if scoped.count('/me/mailFolders/inbox/messages?') != 1 or 'categories' in scoped or scoped.count(URI_SAFE_ID) != 1:
        raise ValueError("the donor's Lookup no longer has the shape this builder re-points")
    lookup['inputs']['parameters']['Uri'] = scoped

    def result(outcome: str, *, hits: bool=False) -> dict:
        return refs.take(categorize, _write_file(list_donor, file_conn, folder=inbox, name=_MM_RESULT_NAME, body=_mm_result_body(outcome, hits=hits)))
    found = {'type': 'If', 'expression': copy.deepcopy(donor_action(categorize, 'Condition')['expression']), 'actions': {'Move_the_message': refs.take(categorize, _graph_post(categorize, _MM_MOVE_URI, json.dumps({'destinationId': destination_id}))), 'Record_moved': {**result('moved'), 'runAfter': {'Move_the_message': ['Succeeded']}}}, 'else': {'actions': {'Record_not_in_inbox': result('not_in_inbox', hits=True)}}, 'runAfter': {'Lookup': ['Succeeded']}}
    guard = {'type': 'If', 'expression': {'and': [{'equals': [f"@body('Parse_JSON')?['schema']", MAIL_MOVE_SCHEMA_TAG]}]}, 'actions': {'Lookup': lookup, 'Condition': found}, 'else': {'actions': {'Record_a_refused_file': result('refused_file')}}, 'runAfter': {'Parse_JSON': ['Succeeded']}}
    delete = refs.take(categorize, donor_action(categorize, 'Delete_file'))
    delete['runAfter'] = {'Is_a_move': ['Succeeded']}
    scope = donor_action(categorize, 'Scope')
    scope['actions'] = {'Get_file_content': get, 'Parse_JSON': parse, 'Is_a_move': guard, 'Delete_file': delete}
    failure = refs.take(categorize, _write_file(list_donor, file_conn, folder=inbox, name=_MM_ERROR_NAME, body=_MM_ERROR_BODY))
    failure['runAfter'] = {'Scope': ['Failed', 'TimedOut']}
    definition = copy.deepcopy(categorize['properties']['definition'])
    definition['triggers'] = {'When_a_file_is_created': trigger}
    definition['actions'] = {'Scope': scope, 'Report_a_failure': failure}
    return {'name': display_name, 'state': 'Stopped', 'connection_references': refs.table(), 'definition': definition}

def _mail_move_from_spec(spec: dict) -> dict:
    outbox = spec.get('outbox', MAIL_MOVE_OUTBOX)
    folder_id = spec.get('folder_id') or resolve_folder_id(outbox)
    return build_mail_move(load_donor(CATEGORIZE_DONOR), load_donor(LIST_SNAPSHOT_DONOR), folder_id, destination_id=spec['destination_id'], outbox=outbox, inbox=spec.get('inbox', MAIL_MOVE_INBOX), display_name=spec.get('display_name') or 'PMA move to MCS Quotes')
_VERBOSE = {'Accept': 'application/json;odata=verbose', 'Content-Type': 'application/json;odata=verbose'}
_NOMETADATA = {'Accept': 'application/json;odata=nometadata'}
FIELD_OPTIONS = 1 | 8 | 16
_PLAIN_NAME = re.compile('[A-Za-z_][A-Za-z0-9_]*')
_XML_NAME = re.compile("\\sName='([^']*)'")

def _column_name(xml: str) -> str:
    found = _XML_NAME.search(xml)
    return _plain_name(found.group(1) if found else '', xml)

def _plain_name(name: str, context: str='') -> str:
    if not _PLAIN_NAME.fullmatch(name):
        raise ValueError(f'column name {name!r} is not a plain identifier: {context[:80]}')
    return name

class _Expr(str):
    pass

def _concat(*parts: str) -> str:
    merged: list[str] = []
    for part in parts:
        if merged and (not isinstance(part, _Expr)) and (not isinstance(merged[-1], _Expr)):
            merged[-1] += part
        else:
            merged.append(part)
    return '@concat(' + ', '.join((p if isinstance(p, _Expr) else f"'{_q(p)}'" for p in merged)) + ')'

def _sp_request(writer: dict, donor_name: str, *, method: str, uri: str, headers: dict, body: Any=None) -> dict:
    action = donor_action(writer, donor_name)
    action.pop('runAfter', None)
    params = action['inputs']['parameters']
    params['parameters/method'] = method
    params['parameters/uri'] = uri
    params['parameters/headers'] = dict(headers)
    if body is None:
        params.pop('parameters/body', None)
    else:
        params['parameters/body'] = body
    return action

def _q(text: str) -> str:
    return text.replace("'", "''")
_CSOM_REQUEST_CONTEXT = '{3747ADCD-A3C3-41B9-BFAB-4A64DD2F1E0A}'
_CSOM_FIELD_LINK_CREATION = '{63FB2C92-8F65-4BBB-A658-B6CD294403F4}'
_CSOM_URI = '_vti_bin/client.svc/ProcessQuery'

def _csom_add_to_form(title: str, *, name: str, ct_id: str) -> str:

    def string(value: str) -> str:
        return f'<Parameter Type="String">{value}</Parameter>'
    return f'<Request xmlns="http://schemas.microsoft.com/sharepoint/clientquery/2009" SchemaVersion="15.0.0.0" LibraryVersion="16.0.0.0" ApplicationName="PMA list builder"><Actions><ObjectPath Id="10" ObjectPathId="9" /><Method Name="Update" Id="11" ObjectPathId="7"><Parameters><Parameter Type="Boolean">false</Parameter></Parameters></Method></Actions><ObjectPaths><StaticProperty Id="0" TypeId="{_CSOM_REQUEST_CONTEXT}" Name="Current" /><Property Id="1" ParentId="0" Name="Web" /><Property Id="2" ParentId="1" Name="Lists" /><Method Id="3" ParentId="2" Name="GetByTitle"><Parameters>{string(xml_escape(title))}</Parameters></Method><Property Id="4" ParentId="3" Name="Fields" /><Method Id="5" ParentId="4" Name="GetByInternalNameOrTitle"><Parameters>{string(name)}</Parameters></Method><Property Id="6" ParentId="3" Name="ContentTypes" /><Method Id="7" ParentId="6" Name="GetById"><Parameters>{string(ct_id)}</Parameters></Method><Property Id="8" ParentId="7" Name="FieldLinks" /><Method Id="9" ParentId="8" Name="Add"><Parameters><Parameter TypeId="{_CSOM_FIELD_LINK_CREATION}"><Property Name="Field" ObjectPathId="5" /></Parameter></Parameters></Method></ObjectPaths></Request>'

def _column_steps(writer: dict, refs: ConnectionRefs, *, title: str, list_uri: str, ct_id: str) -> dict:
    each = "items('Each_column')"

    def note(step: str, action_name: str) -> dict:
        return {'type': 'AppendToArrayVariable', 'inputs': {'name': 'failures', 'value': {'column': f"@{each}?['name']", 'step': step, 'status': f"@outputs('{action_name}')?['statusCode']", 'error': f"@body('{action_name}')"}}, 'runAfter': {action_name: ['Failed']}}

    def branch(action_name: str, action: dict, step: str) -> dict:
        return {action_name: refs.take(writer, action), f'Note_a_failed_{step}': note(step, action_name)}
    find = refs.take(writer, _sp_request(writer, 'Lookup', method='GET', headers=_NOMETADATA, uri=f"{list_uri}/fields?$select=InternalName&$filter=InternalName eq '@{{{each}?['name']}}'"))
    create = _sp_request(writer, 'Create', method='POST', uri=f'{list_uri}/fields/createfieldasxml', headers=_VERBOSE, body={'parameters': {'__metadata': {'type': 'SP.XmlSchemaFieldCreationInformation'}, 'SchemaXml': f"@{{{each}?['xml']}}", 'Options': FIELD_OPTIONS}})
    to_view = _sp_request(writer, 'Create', method='POST', headers=_VERBOSE, uri=f"{list_uri}/defaultview/viewfields/addviewfield('@{{{each}?['name']}}')")
    to_form = _sp_request(writer, 'Create', method='POST', uri=_CSOM_URI, headers={'Accept': 'application/json', 'Content-Type': 'text/xml'}, body=_csom_add_to_form(title, name=f"@{{{each}?['name']}}", ct_id=ct_id))
    refused = "first(body('Add_to_the_form'))?['ErrorInfo']"
    form_steps = branch('Add_to_the_form', to_form, 'form')
    form_steps['Did_the_form_refuse'] = {'type': 'If', 'expression': {'and': [{'equals': [f'@empty({refused})', '@false']}]}, 'actions': {'Note_a_refused_form': {'type': 'AppendToArrayVariable', 'inputs': {'name': 'failures', 'value': {'column': f"@{each}?['name']", 'step': 'form', 'status': "@outputs('Add_to_the_form')?['statusCode']", 'error': f'@{refused}'}}}}, 'else': {'actions': {}}, 'runAfter': {'Add_to_the_form': ['Succeeded']}}
    return {'Find_the_column': find, 'Note_a_failed_find': note('find', 'Find_the_column'), 'Is_it_missing': {'type': 'If', 'expression': {'and': [{'equals': ["@empty(body('Find_the_column')?['value'])", '@true']}]}, 'actions': branch('Create_the_column', create, 'create'), 'else': {'actions': {'Is_it_off_the_view': {'type': 'If', 'expression': {'and': [{'equals': [f"@contains(body('The_view')?['Items'], {each}?['name'])", '@false']}]}, 'actions': branch('Add_to_the_view', to_view, 'view'), 'else': {'actions': {}}}, 'On_the_form': {'type': 'Query', 'inputs': {'from': "@body('The_form')?['value']", 'where': f"@equals(item()?['Name'], {each}?['name'])"}, 'runAfter': {'Is_it_off_the_view': ['Succeeded', 'Failed']}}, 'Is_it_off_the_form': {'type': 'If', 'expression': {'and': [{'equals': ["@empty(body('On_the_form'))", '@true']}]}, 'actions': form_steps, 'else': {'actions': {}}, 'runAfter': {'On_the_form': ['Succeeded']}}}}, 'runAfter': {'Find_the_column': ['Succeeded']}}}

def build_list_builder(writer: dict, folder_id: str, *, title: str, description: str, field_xml: list[str], lookups: list[dict], title_display: str | None, outbox: str, inbox: str, display_name: str) -> dict:
    refs = ConnectionRefs()
    trigger = refs.take(writer, donor_action(writer, 'When_a_file_is_created'))
    trigger['inputs']['parameters']['folderId'] = folder_id
    trigger['metadata'] = {folder_id: _folder_label(outbox)}
    trigger['runtimeConfiguration'] = {'concurrency': {'runs': 1}}
    file_conn = host_of_action(writer, 'Get_file_content')['connectionName']
    list_uri = f"_api/web/lists/getbytitle('{_q(title)}')"
    ct_id = "@{first(body('The_content_type')?['value'])?['StringId']}"
    steps: dict[str, dict] = {}
    prior: str | None = None

    def add(name: str, action: dict, *, after_any: bool=True) -> None:
        nonlocal prior
        action['runAfter'] = {prior: ['Succeeded', 'Failed'] if after_any else ['Succeeded']} if prior else {}
        steps[name] = refs.take(writer, action) if action.get('type') == 'OpenApiConnection' else action
        prior = name

    def read(uri: str) -> dict:
        return _sp_request(writer, 'Lookup', method='GET', uri=uri, headers=_NOMETADATA)
    add('Start_the_log', {'type': 'InitializeVariable', 'inputs': {'variables': [{'name': 'failures', 'type': 'array', 'value': []}]}})
    add('Create_the_list', _sp_request(writer, 'Create', method='POST', uri='_api/web/lists', headers=_VERBOSE, body={'__metadata': {'type': 'SP.List'}, 'BaseTemplate': 100, 'Title': title, 'Description': description}))
    for i, lk in enumerate(lookups):
        add(f'Lookup_target_{i}', read(f"_api/web/lists/getbytitle('{_q(lk['target'])}')?$select=Id"))
    add('The_content_type', read(f"{list_uri}/contenttypes?$select=StringId&$filter=Name eq 'Item'"))
    add('The_view', read(f'{list_uri}/defaultview/viewfields'))
    add('The_form', read(f"{list_uri}/contenttypes('{ct_id}')/fieldlinks?$select=Name"))
    columns = [{'name': _column_name(xml), 'xml': xml} for xml in field_xml]
    for i, lk in enumerate(lookups):
        name = _plain_name(lk['name'], 'lookup')
        columns.append({'name': name, 'xml': f"@{{concat('<Field Type=''Lookup'' Name=''{name}'' StaticName=''{name}'' DisplayName=''{_q(lk['display'])}'' List=''{{', body('Lookup_target_{i}')?['Id'], '}}'' ShowField=''{_q(lk.get('show', 'Title'))}'' />')}}"})
    add('Columns', {'type': 'Compose', 'inputs': columns})
    add('Each_column', {'type': 'Foreach', 'foreach': "@outputs('Columns')", 'actions': _column_steps(writer, refs, title=title, list_uri=list_uri, ct_id=ct_id), 'runtimeConfiguration': {'concurrency': {'repetitions': 1}}})
    if title_display:
        add('Rename_Title', _sp_request(writer, 'Merge', method='POST', uri=f"{list_uri}/fields/getbyinternalnameortitle('Title')", headers={**_VERBOSE, 'X-HTTP-Method': 'MERGE', 'IF-MATCH': '*'}, body={'__metadata': {'type': 'SP.Field'}, 'Title': title_display}))
    add('Read_the_columns', read(f'{list_uri}/fields?$select=Title,InternalName,TypeAsString&$filter=Hidden eq false and ReadOnlyField eq false'))
    add('Read_the_view', read(f'{list_uri}/defaultview/viewfields'))
    add('Read_the_form', read(f"{list_uri}/contenttypes('{ct_id}')/fieldlinks?$select=Name"))
    for i, lk in enumerate(lookups):
        add(f'Read_lookup_{i}', read(f"{list_uri}/fields/getbyinternalnameortitle('{lk['name']}')"))
    parts: list[str] = [f'{{"list": {json.dumps(title)}, "finished_at": "', _Expr('utcNow()'), '", "steps": {']
    for i, name in enumerate((n for n, a in steps.items() if a.get('type') == 'OpenApiConnection')):
        parts += [f'''{(', ' if i else '')}"{name}": "''', _Expr(f"outputs('{name}')?['statusCode']"), '"']
    parts += ['}, "failures": ', _Expr("string(variables('failures'))")]
    for key, name in (('columns', 'Read_the_columns'), ('view', 'Read_the_view'), ('form', 'Read_the_form')):
        parts += [f', "{key}": ', _Expr(f"string(body('{name}'))")]
    parts += [', "lookups": {']
    for i, lk in enumerate(lookups):
        parts += [f"{(', ' if i else '')}{json.dumps(lk['name'])}: ", _Expr(f"string(body('Read_lookup_{i}'))")]
    parts += ['}}']
    report = donor_action(writer, 'Create_file')
    report['inputs']['parameters'] = {'folderPath': inbox, 'name': "@concat('listbuild_result_', utcNow('yyyyMMddTHHmmss'), '.json')", 'body': _concat(*parts)}
    report['inputs']['host']['connectionName'] = file_conn
    add('Write_the_result', report)
    consume = donor_action(writer, 'Delete_file')
    add('Delete_the_go_file', consume, after_any=False)
    definition = copy.deepcopy(writer['properties']['definition'])
    definition['triggers'] = {'When_a_file_is_created': trigger}
    definition['actions'] = steps
    return {'name': display_name, 'state': 'Stopped', 'connection_references': refs.table(), 'definition': definition}

def _list_builder_from_spec(spec: dict) -> dict:
    outbox = spec['outbox']
    folder_id = spec.get('folder_id') or resolve_folder_id(outbox)
    fields = json.loads((REPO / spec['fields_file']).read_text(encoding='utf-8'))
    field_xml = [f['xml'] for f in fields if f.get('list') == spec['title']]
    field_xml += list(spec.get('extra_fields', []))
    return build_list_builder(load_donor(LIST_WRITER_DONOR), folder_id, title=spec['title'], description=spec.get('description', ''), field_xml=field_xml, lookups=spec.get('lookups', []), title_display=spec.get('title_display'), outbox=outbox, inbox=spec['inbox'], display_name=spec['display_name'])

def _ident(text: str) -> str:
    return ''.join((c if c.isalnum() else '_' for c in text))

def _repoint(text: str, *, ident: str, title: str, key: str) -> str:
    donor_ident = _ident(DONOR_LIST_TITLE)
    return text.replace(f'Fields_{donor_ident}', f'Fields_{ident}').replace(f'Get_items_{donor_ident}', f'Get_items_{ident}').replace(f"getbytitle('{DONOR_LIST_TITLE}')", f"getbytitle('{title}')").replace(f'"list": "{DONOR_LIST_TITLE}"', f'"list": "{title}"').replace(f'list_snapshot_{DONOR_LIST_KEY}_', f'list_snapshot_{key}_')

def build_list_snapshot(spec: dict, donor: dict | None=None) -> dict:
    donor = donor or load_donor(LIST_SNAPSHOT_DONOR)
    definition = copy.deepcopy(donor['properties']['definition'])
    trigger = definition['triggers']['Recurrence']
    for block in ('recurrence', 'evaluatedRecurrence'):
        if block in trigger:
            trigger[block] = {'frequency': spec.get('frequency', 'Hour'), 'interval': spec.get('every_hours', 1), 'startTime': spec['start_time'], 'timeZone': spec.get('time_zone', 'Central Standard Time')}
    site, inbox = (spec['site'], spec['inbox'])
    actions: dict[str, dict] = {}
    previous: str | None = None
    for entry in spec['lists']:
        title, key, list_id = (entry['title'], entry['key'], entry['list_id'])
        ident = _ident(title)
        fields_name, items_name, file_name = (f'Fields_{ident}', f'Get_items_{ident}', f'Create_file_{ident}')
        fields = donor_action(donor, DONOR_FIELDS)
        params = fields['inputs']['parameters']
        params['dataset'] = site
        params['parameters/uri'] = _repoint(params['parameters/uri'], ident=ident, title=title, key=key)
        items = donor_action(donor, DONOR_ITEMS)
        items['inputs']['parameters']['dataset'] = site
        items['inputs']['parameters']['table'] = list_id
        items['runAfter'] = {fields_name: ['Succeeded']}
        create = donor_action(donor, DONOR_FILE)
        params = create['inputs']['parameters']
        params['folderPath'] = inbox
        params['name'] = _repoint(params['name'], ident=ident, title=title, key=key)
        params['body'] = _repoint(params['body'], ident=ident, title=title, key=key)
        create['runAfter'] = {items_name: ['Succeeded']}
        block = donor_action(donor, DONOR_SCOPE)
        block['actions'] = {fields_name: fields, items_name: items, file_name: create}
        block['runAfter'] = {previous: ['Succeeded']} if previous else {}
        actions[ident] = block
        previous = ident
    definition['actions'] = actions
    return {'name': spec.get('display_name', 'PMA List snapshot'), 'state': spec.get('state', 'Stopped'), 'connection_references': connection_refs_from_donor(donor), 'definition': definition}

def spec_from_list_snapshot(donor: dict) -> dict:
    definition = donor['properties']['definition']
    rec = definition['triggers']['Recurrence']['recurrence']
    site = inbox = None
    lists = []
    for block in definition['actions'].values():
        inner = block['actions']
        fields = next((v for k, v in inner.items() if k.startswith('Fields_')))
        items = next((v for k, v in inner.items() if k.startswith('Get_items_')))
        create = next((v for k, v in inner.items() if k.startswith('Create_file_')))
        uri = fields['inputs']['parameters']['parameters/uri']
        title = uri.split("getbytitle('", 1)[1].split("')", 1)[0]
        name_expr = create['inputs']['parameters']['name']
        key = name_expr.split('list_snapshot_', 1)[1].split("_'", 1)[0]
        lists.append({'title': title, 'key': key, 'list_id': items['inputs']['parameters']['table']})
        site = fields['inputs']['parameters']['dataset']
        inbox = create['inputs']['parameters']['folderPath']
    return {'kind': 'list_snapshot', 'site': site, 'inbox': inbox, 'frequency': rec.get('frequency', 'Hour'), 'every_hours': rec.get('interval', 1), 'start_time': rec['startTime'], 'time_zone': rec.get('timeZone', 'Central Standard Time'), 'lists': lists}
SPEC_KINDS = {'list_snapshot': lambda spec: build_list_snapshot(spec), 'reply_owed': _reply_owed_from_spec, 'teams_digest': _teams_digest_from_spec, 'approvals': _approvals_from_spec, 'draft_attach': _draft_attach_from_spec, 'mail_move': _mail_move_from_spec, 'list_builder': _list_builder_from_spec}
ROUNDTRIP_DONORS = {'list_snapshot': (LIST_SNAPSHOT_DONOR, spec_from_list_snapshot, build_list_snapshot)}

def load_spec(path: Path) -> dict:
    spec = json.loads(Path(path).read_text(encoding='utf-8'))
    if spec.get('kind') not in SPEC_KINDS:
        raise ValueError(f"spec kind {spec.get('kind')!r} has no builder; known: {sorted(SPEC_KINDS)}")
    return spec

def build_from_spec(spec: dict) -> dict:
    return SPEC_KINDS[spec['kind']](spec)

def roundtrip(kind: str='list_snapshot') -> tuple[bool, dict, dict]:
    donor_name, recover, build = ROUNDTRIP_DONORS[kind]
    donor = load_donor(donor_name)
    original = donor['properties']['definition']
    rebuilt = build(recover(donor), donor)['definition']
    same = json.dumps(original, sort_keys=True) == json.dumps(rebuilt, sort_keys=True)
    return (same, original, rebuilt)
_SIDECAR = '<?xml version="1.0" encoding="utf-8"?>\n<Workflow WorkflowId="{{{wid}}}" Name="{name}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n  <JsonFileName>/Workflows/{stem}.json</JsonFileName>\n  <Type>1</Type>\n  <Subprocess>0</Subprocess>\n  <Category>5</Category>\n  <Mode>0</Mode>\n  <Scope>4</Scope>\n  <OnDemand>0</OnDemand>\n  <TriggerOnCreate>0</TriggerOnCreate>\n  <TriggerOnDelete>0</TriggerOnDelete>\n  <AsyncAutodelete>0</AsyncAutodelete>\n  <SyncWorkflowLogOnFailure>0</SyncWorkflowLogOnFailure>\n  <StateCode>{state}</StateCode>\n  <StatusCode>{status}</StatusCode>\n  <RunAs>1</RunAs>\n  <IsTransacted>1</IsTransacted>\n  <IntroducedVersion>1.0.0.0</IntroducedVersion>\n  <IsCustomizable>1</IsCustomizable>\n  <BusinessProcessType>0</BusinessProcessType>\n  <IsCustomProcessingStepAllowedForOtherPublishers>1</IsCustomProcessingStepAllowedForOtherPublishers>\n  <ModernFlowType>0</ModernFlowType>\n  <PrimaryEntity>none</PrimaryEntity>\n  <LocalizedNames>\n    <LocalizedName languagecode="1033" description="{name}" />\n  </LocalizedNames>\n</Workflow>\n'

def stage_solution(flow: dict, stage: Path, *, donor_dir: Path=SOLUTION_DIR, only_new: bool=False, activated: bool=False) -> dict:
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(donor_dir, stage)
    name = flow['name']
    wid = workflow_id_for(name)
    stem = f"{name.replace(' ', '')}-{str(wid).upper()}"
    workflow = {'properties': {'connectionReferences': {key: {'runtimeSource': 'embedded', 'connection': {'connectionReferenceLogicalName': ref['connectionName']}, 'api': {'name': ref['id'].rsplit('/', 1)[-1]}} for key, ref in flow['connection_references'].items()}, 'definition': flow['definition'], 'templateName': None}, 'schemaVersion': '1.0.0.0'}
    (stage / 'Workflows' / f'{stem}.json').write_text(json.dumps(workflow, indent=2) + '\n', encoding='utf-8')
    (stage / 'Workflows' / f'{stem}.json.data.xml').write_text(_SIDECAR.format(wid=wid, name=name, stem=stem, state=1 if activated else 0, status=2 if activated else 1), encoding='utf-8')
    if only_new:
        for stale in (stage / 'Workflows').iterdir():
            if not stale.name.startswith(stem):
                stale.unlink()
        kept = _keep_only_connection_references(stage / 'Other' / 'Customizations.xml', {ref['connectionName'] for ref in flow['connection_references'].values()})
        _drop_root_components(stage / 'Other' / 'Solution.xml')
    else:
        kept = None
    added = _add_root_component(stage / 'Other' / 'Solution.xml', wid)
    return {'workflow_id': str(wid), 'stem': stem, 'root_component_added': added, 'only_new': only_new, 'connection_references_kept': kept, 'activated': activated}

def _drop_root_components(solution_xml: Path) -> int:
    text = solution_xml.read_text(encoding='utf-8-sig')
    entries = re.findall('[ \\t]*<RootComponent\\b[^>]*/>\\n?', text)
    if not entries:
        return 0
    body = re.search('<RootComponents>.*?</RootComponents>', text, re.S)
    if body is None:
        raise ValueError('Solution.xml has no <RootComponents> to empty')
    text = text.replace(body.group(0), '<RootComponents>\n  </RootComponents>')
    solution_xml.write_text(text, encoding='utf-8')
    return len(entries)

def _keep_only_connection_references(customizations: Path, keep: set[str]) -> list[str]:
    text = customizations.read_text(encoding='utf-8-sig')
    kept: list[str] = []
    for block in re.findall('[ \\t]*<connectionreference\\b.*?</connectionreference>\\n?', text, re.S):
        name = re.search('connectionreferencelogicalname="([^"]+)"', block)
        if name and name.group(1) in keep:
            kept.append(name.group(1))
        else:
            text = text.replace(block, '')
    customizations.write_text(text, encoding='utf-8')
    return sorted(kept)

def _add_root_component(solution_xml: Path, wid: uuid.UUID) -> bool:
    text = solution_xml.read_text(encoding='utf-8-sig')
    entry = f'<RootComponent type="29" id="{{{wid}}}" behavior="0" />'
    if str(wid) in text:
        return False
    marker = '</RootComponents>'
    if marker not in text:
        raise ValueError('Solution.xml has no <RootComponents> to extend')
    text = text.replace(marker, f'    {entry}\n  {marker}')
    solution_xml.write_text(text, encoding='utf-8')
    return True
OUTAGE_RETRY_POLICY = {'type': 'exponential', 'count': 10, 'interval': 'PT1M', 'minimumInterval': 'PT1M', 'maximumInterval': 'PT1H'}
_RETRYABLE_TYPES = ('OpenApiConnection', 'ApiConnection', 'Http')

def with_retry_policy(workflow: dict, actions: list[str], policy: dict=OUTAGE_RETRY_POLICY) -> dict:
    out = copy.deepcopy(workflow)
    tree = out['properties']['definition']['actions']
    for name in actions:
        action = _find_named(tree, name)
        if action is None:
            raise ValueError(f'the flow has no action named {name!r}')
        if action.get('type') not in _RETRYABLE_TYPES:
            raise ValueError(f"{name!r} is a {action.get('type')} action, which takes no retry policy")
        action.setdefault('inputs', {})['retryPolicy'] = dict(policy)
    return out

def with_encoded_message_id(workflow: dict, action: str=DONOR_GRAPH_ACTION) -> dict:
    out = copy.deepcopy(workflow)
    node = _find_named(out['properties']['definition']['actions'], action)
    if node is None:
        raise ValueError(f'the flow has no action named {action!r}')
    params = node.get('inputs', {}).get('parameters', {})
    uri = params.get('Uri')
    if not isinstance(uri, str):
        raise ValueError(f'{action!r} sends no Uri')
    if URI_SAFE_ID in uri:
        raise ValueError(f'{action!r} already sends the Message-ID percent-encoded')
    params['Uri'] = encode_lookup_uri(uri)
    return out

def stage_in_place(workflow: dict, stem: str, stage: Path, *, donor_dir: Path=SOLUTION_DIR) -> dict:
    sidecar_path = donor_dir / 'Workflows' / f'{stem}.json.data.xml'
    if not sidecar_path.exists():
        raise ValueError(f'no exported sidecar for {stem} under {donor_dir}')
    sidecar = sidecar_path.read_text(encoding='utf-8-sig')
    wid_match = re.search('WorkflowId="\\{([0-9a-fA-F-]{36})\\}"', sidecar)
    if wid_match is None:
        raise ValueError(f'{sidecar_path.name} carries no WorkflowId')
    wid = uuid.UUID(wid_match.group(1))
    state_match = re.search('<StateCode>(\\d+)</StateCode>', sidecar)
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(donor_dir, stage)
    workflows = stage / 'Workflows'
    for other in workflows.iterdir():
        if other.name not in (f'{stem}.json', f'{stem}.json.data.xml'):
            other.unlink()
    (workflows / f'{stem}.json').write_text(json.dumps(workflow, indent=2) + '\n', encoding='utf-8')
    names = {ref['connection']['connectionReferenceLogicalName'] for ref in workflow['properties'].get('connectionReferences', {}).values()}
    kept = _keep_only_connection_references(stage / 'Other' / 'Customizations.xml', names)
    missing = sorted(names - set(kept))
    if missing:
        raise ValueError(f"the solution declares no connection reference {', '.join(missing)}")
    _drop_root_components(stage / 'Other' / 'Solution.xml')
    _add_root_component(stage / 'Other' / 'Solution.xml', wid)
    return {'workflow_id': str(wid), 'stem': stem, 'connection_references_kept': kept, 'state_code': int(state_match.group(1)) if state_match else None}

def _flow_for_cli(args) -> dict:
    if getattr(args, 'spec', None):
        return build_from_spec(load_spec(Path(args.spec)))
    folder_id = args.folder_id or resolve_folder_id(REPLIES_OUTBOX)
    return build_reply_owed(load_donor(CATEGORIZE_DONOR), load_donor(PLANNER_DONOR), folder_id)

def main(argv: list[str] | None=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='verb', required=True)
    bld = sub.add_parser('build', help='build any flow from its spec')
    bld.add_argument('spec')
    bld.add_argument('--out', default=None)
    rt = sub.add_parser('roundtrip', help='rebuild a donor from its own spec and diff')
    rt.add_argument('kind', nargs='?', default='list_snapshot', choices=sorted(ROUNDTRIP_DONORS))
    ro = sub.add_parser('reply-owed', help='build flows/reply_owed.flow.json')
    ro.add_argument('--out', default=str(REPO / 'flows' / 'reply_owed.flow.json'))
    ro.add_argument('--folder-id', default=None, help='skip the rclone lookup (for a folder not yet reachable)')
    fid = sub.add_parser('folder-id', help='resolve a remote folder to a trigger folderId')
    fid.add_argument('remote_path')
    sol = sub.add_parser('solution', help='stage an importable solution with the flow added')
    sol.add_argument('--stage', default=None, help='staging directory (default: a temp dir)')
    sol.add_argument('--folder-id', default=None)
    sol.add_argument('--spec', default=None, help='build this spec instead of reply-owed')
    sol.add_argument('--only-new', action='store_true', help='declare only the new flow and its connection references (the running flows are not in the package)')
    sol.add_argument('--activated', action='store_true', help='stage StateCode 1: ONLY for re-importing a flow he has already turned on, as a running flow exports itself')
    rty = sub.add_parser('retry', help="stage an in-place update that gives a running flow's actions the outage retry policy")
    rty.add_argument('stem', help="the flow's exported file stem, e.g. PMAcategorizeemails-3CB9695A-67B3-F111-AAAC-000D3A3568A9")
    rty.add_argument('--actions', required=True, help='comma-separated action names')
    rty.add_argument('--donor-dir', default=str(SOLUTION_DIR), help='the unpacked solution to stage from: pass a FRESH export')
    rty.add_argument('--stage', default=None, help='staging directory')
    enc = sub.add_parser('encode-id', help="stage an in-place update that percent-encodes the Message-ID in a running flow's Lookup")
    enc.add_argument('stem', help="the flow's exported file stem, e.g. PMAcategorizeemails-3CB9695A-67B3-F111-AAAC-000D3A3568A9")
    enc.add_argument('--action', default=DONOR_GRAPH_ACTION, help='the Graph call to edit')
    enc.add_argument('--donor-dir', default=str(SOLUTION_DIR), help='the unpacked solution to stage from: pass a FRESH export')
    enc.add_argument('--stage', default=None, help='staging directory')
    args = parser.parse_args(argv)
    if args.verb in ('retry', 'encode-id'):
        donor_dir = Path(args.donor_dir)
        workflow = json.loads((donor_dir / 'Workflows' / f'{args.stem}.json').read_text(encoding='utf-8-sig'))
        if args.verb == 'retry':
            names = [a.strip() for a in args.actions.split(',') if a.strip()]
            edited = with_retry_policy(workflow, names)
            edit_line = f"  retry policy  on {', '.join(names)}: {json.dumps(OUTAGE_RETRY_POLICY)}"
        else:
            edited = with_encoded_message_id(workflow, args.action)
            edit_line = f'  message id    percent-encoded in {args.action} (%, #, & and +)'
        stage = Path(args.stage) if args.stage else Path('/tmp/pma_solution_stage')
        info = stage_in_place(edited, args.stem, stage, donor_dir=donor_dir)
        print(f'staged {stage}')
        print(f'  flow          {args.stem}')
        print(f"  workflow id   {info['workflow_id']}  (its own: the import replaces it in place)")
        print(f"  state code    {info['state_code']}  (kept from its export)")
        print(edit_line)
        print(f"  references    {', '.join(info['connection_references_kept'])}")
        print()
        print('Then, to load it:')
        print(f'  pac solution pack --zipfile /tmp/PMA_{args.verb}.zip --folder {stage} --packagetype Unmanaged')
        print(f'  pac solution import --path /tmp/PMA_{args.verb}.zip')
        return 0
    if args.verb == 'folder-id':
        print(resolve_folder_id(args.remote_path))
        return 0
    if args.verb == 'roundtrip':
        same, original, rebuilt = roundtrip(args.kind)
        print(f"{args.kind}: {('identical' if same else 'DIFFERS')}")
        if not same:
            a, b = (json.dumps(original, indent=1, sort_keys=True), json.dumps(rebuilt, indent=1, sort_keys=True))
            import difflib
            print('\n'.join(list(difflib.unified_diff(a.splitlines(), b.splitlines(), 'donor', 'rebuilt', lineterm=''))[:60]))
            return 1
        return 0
    if args.verb == 'build':
        flow = build_from_spec(load_spec(Path(args.spec)))
        out = Path(args.out) if args.out else REPO / 'flows' / f'{Path(args.spec).stem}.flow.json'
        out.write_text(json.dumps(flow, indent=2) + '\n', encoding='utf-8')
        print(f'wrote {(out.relative_to(REPO) if out.is_relative_to(REPO) else out)}')
        print(f"  flow   {flow['name']}  ({flow['state']})")
        for key, ref in flow['connection_references'].items():
            print(f"  connref {key:32s} {ref['connectionName']}")
        return 0
    if args.verb == 'solution':
        flow = _flow_for_cli(args)
        stage = Path(args.stage) if args.stage else Path('/tmp/pma_solution_stage')
        info = stage_solution(flow, stage, only_new=args.only_new, activated=args.activated)
        print(f'staged {stage}')
        if info['only_new']:
            print(f"  payload       ONLY the new flow + {len(info['connection_references_kept'])} connection references; the running flows are not in it")
            for name in info['connection_references_kept']:
                print(f'                  {name}')
        print(f"  flow          {flow['name']}")
        print(f"  workflow id   {info['workflow_id']}  (derived from the name: re-import updates)")
        print('  state         Activated (StateCode 1) — keeps a flow he turned on, on' if info['activated'] else '  state         Draft/Off (StateCode 0) — the import is dark')
        print(f"  root component added: {info['root_component_added']}")
        print()
        print('Then, to load it (the donor tree is untouched):')
        print(f'  pac solution pack --zipfile /tmp/PMA_new.zip --folder {stage} --packagetype Unmanaged')
        print('  pac solution import --path /tmp/PMA_new.zip')
        return 0
    folder_id = args.folder_id or resolve_folder_id(REPLIES_OUTBOX)
    flow = build_reply_owed(load_donor(CATEGORIZE_DONOR), load_donor(PLANNER_DONOR), folder_id)
    out = Path(args.out)
    out.write_text(json.dumps(flow, indent=2) + '\n', encoding='utf-8')
    print(f'wrote {(out.relative_to(REPO) if out.is_relative_to(REPO) else out)}')
    print(f'  trigger folder {folder_id}')
    print(f"  state          {flow['state']}  (a flow_on op starts it)")
    for key, ref in flow['connection_references'].items():
        print(f"  connref        {key:32s} {ref['connectionName']}")
    return 0
if __name__ == '__main__':
    sys.exit(main())

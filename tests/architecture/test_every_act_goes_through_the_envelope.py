"""Outward client calls must have an inventoried executor or a non-act use."""

# ruff: noqa: E501
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

from nora.memory.domain.act_executors import EXECUTORS

NORA = Path(__file__).resolve().parents[2] / "nora"

CLIENT_METHODS = {
    "delivery": {
        "send", "send_message", "send_text", "sendmail", "sendall", "sendto",
        "send_message_to_user", "send_str", "send_json", "send_bytes", "post_comment",
        "sendMessage", "sendReaction", "react", "add_reaction", "remove_reaction", "typing",
        "edit_message", "edit_original_response", "delete_message", "defer", "edit", "sync",
    },
    "http": {"post", "put", "patch", "delete", "request", "ws_connect", "urlopen"},
    "broker": {"xadd", "publish"},
    "mcp": {"stream", "call_tool", "call_tool_async", "call_tool_sync"},
    "process": {
        "create_subprocess_exec", "create_subprocess_shell", "Popen", "check_call",
        "check_output", "system", "execve", "spawnve",
    },
    "startup": {"bulk_upsert_global_commands", "bulk_upsert_guild_commands"},
}
_METHODS = frozenset.union(*(frozenset(value) for value in CLIENT_METHODS.values()))
_DESTINATION_TABLES = {"DOCUMENTS", "DOCUMENT_REVISION", "DOCUMENT_STATE", "MUSIC_QUEUE"}
_NETWORK_NAMESPACES = {"urllib", "http", "email"}


def _import_key(name: str) -> str:
    root, _, _ = name.partition(".")
    return name if root in _NETWORK_NAMESPACES else root


class Source(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stack: list[str] = []
        self.imports: set[str] = set()
        self.calls: Counter[str] = Counter()
        self.executors: set[str] = set()
        self.edges: set[tuple[str, str]] = set()

    def visit_Import(self, node: ast.Import) -> None:
        self.imports.update(_import_key(alias.name) for alias in node.names)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and not node.level:
            if node.module in _NETWORK_NAMESPACES:
                self.imports.update(_import_key(f"{node.module}.{a.name}") for a in node.names)
            else:
                self.imports.add(_import_key(node.module))

    def _nested(self, node) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _nested  # noqa: N815 - AST visitor protocol
    visit_AsyncFunctionDef = _nested  # noqa: N815 - AST visitor protocol
    visit_ClassDef = _nested  # noqa: N815 - AST visitor protocol

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and node.value in EXECUTORS:
            self.executors.add(node.value)

    def visit_Call(self, node: ast.Call) -> None:
        callee = node.func
        if isinstance(callee, ast.Attribute):
            self._attribute_call(callee, node)
        elif isinstance(callee, ast.Name) and callee.id in _METHODS:
            self.calls[f"{'.'.join(self.stack)} {callee.id}"] += 1
        self.generic_visit(node)

    def _attribute_call(self, callee: ast.Attribute, node: ast.Call) -> None:
        name = ast.unparse(callee)
        where = ".".join(self.stack)
        self.edges.add((where, name))
        first = ast.unparse(node.args[0]) if node.args else ""
        if callee.attr == "import_module" and node.args:
            module = node.args[0]
            if isinstance(module, ast.Constant) and isinstance(module.value, str):
                self.imports.add(_import_key(module.value))
        destination = (
            name in {"sa.insert", "sa.update", "sa.delete"} and first in _DESTINATION_TABLES
        )
        process = name in {"subprocess.run", "subprocess.call", "os.execv", "os.execl"}
        if callee.attr in _METHODS or destination or process:
            # Request selectors and executable names distinguish the writes and reads
            # that happen to use the same transport method.
            selector = first if destination or callee.attr in CLIENT_METHODS["http"] else ""
            key = f"{where} {name} {selector}".strip()
            self.calls[key] += 1


def _read_sources() -> dict[str, Source]:
    result = {}
    for path in sorted(NORA.rglob("*.py")):
        source = Source()
        source.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        result[path.relative_to(NORA).as_posix()] = source
    return result


# Newly imported libraries are reviewed before they can reach an outward client.
IMPORTED_LIBRARIES = frozenset(['PIL',
 '__future__',
 'aiohttp',
 'alembic',
 'argparse',
 'array',
 'asyncpg',
 'ast',
 'asyncio',
 'base64',
 'binascii',
 'bisect',
 'boto3',
 'botocore',
 'calendar',
 'collections',
 'concurrent',
 'contextlib',
 'contextvars',
 'copy',
 'cryptography',
 'csv',
 'dataclasses',
 'datetime',
 'decimal',
 'errno',
 'discord',
 'enum',
 'fcntl',
 'fnmatch',
 'functools',
 'gc',
 'gzip',
 'graphlib',
 'hashlib',
 'heapq',
 'hmac',
 'html',
 'http.HTTPStatus',  # Reason phrases for replayed HTTP responses.
 'httpx',
 'httpx2',
 'importlib',
 'inspect',
 'io',
 'ipaddress',
 'itertools',
 'json',
 'jsonschema',
 'jwt',
 'logging',
 'math',
 'mimetypes',
 'multidict',  # Case-insensitive headers for replayed HTTP responses.
 'multiprocessing',  # The eval trial guard refuses its process starts.
 'mypy_boto3_s3',
 'nora',
 'openai',
 'opentelemetry',
 'os',
 'pathlib',
 'pickle',  # The learning child's work and answer, both written by this process.
 'platform',
 'pgvector',
 'prometheus_client',
 'pydantic',
 'pydantic_core',
 'pypdf',
 'random',
 're',
 'redis',
 'requests',  # The trace exporter's client, handed to it with a signature; Nora sends nothing by it.
 'resource',
 'secrets',
 'sentry_sdk',
 'shlex',
 'shutil',
 'signal',
 'socket',
 'sqlalchemy',
 'sqlite3',
 'ssl',
 'stat',
 'statistics',
 'strands',
 'string',
 'structlog',
 'subprocess',
 'sys',
 'tempfile',
 'threading',
 'time',
 'tomlkit',
 'tomllib',
 'traceback',
 'types',
 'typing',
 'typing_extensions',
 'unicodedata',
 'unittest',
 'urllib.error',
 'urllib.parse',
 'urllib.request',
 'urllib3',  # The errors that AWS's library lets through; nothing is sent with it.
 'uuid',
 'wave',  # The WAV container around Vertex TTS PCM; no I/O of its own.
 'weakref',
 'xml',
 'yaml',
 'yarl',
 'yt_dlp',
 'zipfile',
 'zlib',
 'zoneinfo'])

ORY_OWN_RECORDS = {
    # Keto, Kratos and Hydra hold Nora's identity, access and client sign-in records in her
    # own deployment.
    # The second is the first on its way out, with a signature.
    "infra/ory/http.py": {"request session.request method": 1, "_signing._signed send": 1},
    "infra/ory/hydra.py": {
        "HydraClient.introspect request": 1, "HydraClient._put request": 1,
        "HydraClient.consent_request request": 1, "HydraClient.client_sign_ins request": 1,
        "HydraClient._end request": 1,
    },
    "infra/ory/hydra_walk.py": {"HydraWalk._said request": 1},
    "infra/ory/keto.py": {
        "KetoClient.batch_check request": 1,
        "KetoClient.patch_tuples request": 1, "KetoClient.all_tuples request": 1,
    },
    "infra/ory/kratos.py": {
        "KratosClient.create_identity request": 1, "KratosClient.get_identity request": 1,
        "KratosClient.get_by_external_id request": 1, "KratosClient.states_of request": 1,
        "KratosClient.set_state request": 1,
        "KratosClient._set_trait request": 1, "KratosClient.list_sessions request": 1,
        "KratosClient.drop_sessions request": 1, "KratosClient.drop_session request": 1,
        "KratosClient.create_recovery_code request": 1,
        "KratosPublicClient.whoami request": 1,
        "KratosPublicClient.complete_recovery_code request": 1,
        "KratosPublicClient.logout request": 1,
    },
    "infra/ory/kratos_providers.py": {
        "KratosProviderClient._public request": 1, "KratosProviderClient.accounts_of request": 1,
        "KratosProviderClient.all_accounts request": 1,
        "KratosProviderClient.replace_accounts request": 1,
        "KratosProviderClient.remove_stranger request": 2,
    },
    "infra/ory/kratos_proofs.py": {
        "KratosProofClient.proofs request": 1, "KratosProofClient.set_notes request": 1,
        "KratosProofClient.remove_totp request": 1, "KratosProofClient._begin request": 1,
        "KratosProofClient._submit request": 1,
    },
}

# This inventory includes transport reads, custody and other non-act uses.
KNOWN_CALLS = {
 # A look of a live call: the same pass record as a look of any other, and no act.
 'agent/live_looks.py': {'_run tool.stream': 1},
 # The lines of a live call carry its sound and words; what is said is kept as a line of the record,
 # and what is asked for is a portal turn, whose acts are its own.
 'calls/adapters/door.py': {
     "DoorCalls.carry self.session.ws_connect self.host_url.rstrip('/') + CALLS_PATH": 1,
     'DoorCalls.carry host.send_str': 1, 'DoorCalls.carry page.send_str': 1,
     '_pass_on target.send_bytes': 1, '_pass_on target.send_str': 1},
 'calls/adapters/gemini.py': {
     'GeminiLive.connect self._session.ws_connect self._address': 1,
     'GeminiLive.connect line.send': 1, '_Line._live self.send': 1, '_Line._answer self.send': 1,
     '_Line.send self._socket.send_json': 1, '_Line.tell self.send': 1},
 'calls/adapters/host.py': {
     'CallHost._call self._session.ws_connect self._url': 1, '_Page.play self._line.send_bytes': 1,
     '_Page.say self._line.send_str': 1, '_Pass.tell self._socket.send_str': 1},
 'calls/adapters/pass_line.py': {
     'PassLines._carry line.send_str': 2, '_Conversation._tell self._line.send_str': 1},
 'agent/comprehend_tools.py': {'ComprehendRead.stream self._inner.stream': 1,
                               'HistoricalRead.stream self._inner.stream': 1},
 'agent/bedrock.py': {'ConverseModel.stream super().stream': 1},
 'agent/punctuation.py': {'DashFreeOpenAIModel.stream super().stream': 1},
 'agent/run_budget_transport.py': {'_dispatch stream': 1},
 'agent/span_parity.py': {'_ValidationObserver.stream self._tool.stream': 1},
 'agent/computer_ctx.py': {'_cctx__make_blob_row._computer_blob c.blob_store.put': 1},
 'agent/guards.py': {'Deliverer.deliver send': 1,
                     'Deliverer.deliver.send adapter.send': 1,
                     'Deliverer.react react': 1,
                     'Deliverer.react.react self._adapter.react': 1},
 'agent/mcp.py': {'stream_mounted envelope.stream': 1, 'stream_mounted tool.stream': 1},
 'agent/room_routing.py': {'CheckedTool.stream self._tool.stream': 1,
                           'RoomRoutedTool.stream target.stream': 1},
 'agent/tool_deps.py': {'ToolDeps._keep_fetched_media self.blob_store.put': 1},
 'agent/unsent.py': {'UnsentWords.send h.send': 1},
 'app/clean_notes_cli.py': {"apply notes.put one['kind']": 1},
 'app/compute_poller.py': {'ComputeJobPoller._keep self._blobs.put': 1},
 # Asks a service whether a key that was given is good. The query of a search is fixed.
 'app/connection_trials.py': {"_ask session.request 'GET' if asked.body is None else 'POST'": 1},
 'app/computer_queue.py': {"_lifecycle_work lifecycle.request 'acquire'": 1,
                           "_lifecycle_work lifecycle.request 'release'": 1},
 'app/computer_task_acts.py': {'ComputerTaskActs._publish self._redis.xadd': 1},
 # A nudge says where recorded work waits, and nobody outside hears of it.
 'app/loop_nudges.py': {'LoopNudges.send self._queue.send': 1},
 'app/page_faults_api.py': {'page_faults_route._take sender.send': 1},
 'app/set_up_cli.py': {"answers http.post f'{origin}/v1/sign-in/ways'": 1},
 'app/social_custody.py': {'SocialCustody.keep self._blobs.put': 1},
 'app/social_expiry.py': {'StoryMediaExpiry._delete self._blobs.delete': 1},
 # Whoever runs Nora erases a unit at the host: no act of hers.
 'app/units_cli.py': {'_delete_bytes blobs.delete': 1},
 'infra/sql/unit_erasure.py': {'SqlUnitErasure.finish sa.delete UNIT_ERASURE': 1},
 'app/stopping.py': {'begin_again os.execv': 1},
 'app/summons.py': {'SummonsOccasion._answer self._client.post card.shortcode': 1,
                    'SummonsOccasion._flush self._client.post_comment': 1},
 'computer/adapters/tools/export.py': {'_computer_export__stage_file c.blob_store.put': 1},
 'computer/adapters/tools/sandbox.py': {'_make_computer_edit.computer_edit runtime.edit': 1},
 'computer/adapters/tools/transfer.py': {'_copy_in_put runtime.put': 1},
 'computer/wire.py': {"_scoped_computer_queues._reconcile_scope lifecycle.request 'observe'": 1},
 # A draft's change notice is queued on the change's own transaction, part of that act.
 'conversation/adapters/drafts_store.py': {'SqlDrafts.add publish': 1, '_change publish': 1,
                                           'SqlDrafts._remove sa.delete DRAFTS': 1,
                                           'SqlDrafts._remove publish': 1},
 'conversation/adapters/tools/replies.py': {'_make_react_to_message.react_to_message deliverer.react': 1,
                                            '_make_relay_text.relay_text relay.send': 1},
 # Her line is the act; the wordless notice that rings a device about it settles nothing.
 'conversation/adapters/web_push.py': {'WebPush.ring session.post address': 1},
 'conversation/adapters/notified_devices.py': {'SqlNotifiedDevices._once publish': 1,
                                               'SqlNotifiedDevices.add._apply sa.delete NOTIFIED_DEVICE': 1,
                                               'SqlNotifiedDevices.add._apply publish': 1,
                                               'SqlNotifiedDevices._forget publish': 1,
                                               'SqlNotifiedDevices._forget sa.delete NOTIFIED_DEVICE': 1,
                                               'SqlNotifiedDevices.remove._apply sa.delete NOTIFIED_DEVICE': 1,
                                               'SqlOpenPortals.closed sa.delete PORTAL_OPEN': 1,
                                               'SqlOpenPortals.opened sa.delete PORTAL_OPEN': 1},
 'documents/adapters/tools.py': {'_document_publish__publish c.documents.publish': 1,
                                 '_make_session_document_revise.document_revise service.publish': 1},
 'engagement/stages/deliver.py': {'send_unsent_words unsent.send': 1},
 'engagement/stages/indicate.py': {'_react.call react': 1},
 'infra/computer/browser.py': {'CdpConnection._request self._ws.send_str': 1,
                               'connect_browser_cdp.connect session.ws_connect ws_url': 1,
                               'open_browser session.ws_connect ws_url': 1},
 'infra/computer/client.py': {"ComputerdRuntime._post_json session.post f'{self._base}/{op}'": 1,
                              "ComputerdRuntime._fetched session.post f'{self._base}/fetch'": 1,
                              "ComputerdRuntime._put_bytes session.post f'{self._base}/put'": 1},
 # The other side of `computer.run`, whose text is sent to a rented machine and never runs here.
 'infra/computer/in_machine.py': {'run subprocess.Popen': 1},
 'infra/computer/lifecycle.py': {"HostLifecycleClient._request session.post 'http://localhost/lifecycle'": 1},
 'infra/computer/manager.py': {'ScopeBrowserManager._stop_guest s.post url': 1,
                               "ScopeBrowserManager._sweep_scope self._lifecycle.request 'observe'": 1,
                               "ScopeBrowserManager._sweep_segment self._lifecycle.request 'idle-stop'": 1,
                               'ScopeBrowserManager.capture self._runtime.put': 1},
 'infra/computer/probe.py': {'ComputerdProbe._answered session.post self._url': 1},
 'infra/computer/scoped.py': {'ScopedComputerdRuntime.edit rt.edit': 1,
                              'ScopedComputerdRuntime.put rt.put': 1},
 'infra/embedder.py': {'LlamaEmbedder._call session.request method': 1},
 'infra/external_files/google_drive.py': {'GoogleDriveSource._get client.stream': 1},
 'infra/external_files/parse.py': {'parse_isolated asyncio.create_subprocess_exec': 1},
 'infra/external_files/text.py': {'_Package.targets self.stream': 1,
                                  '_docx pkg.stream': 1,
                                  '_pptx pkg.stream': 2,
                                  '_xlsx pkg.stream': 3},
 'infra/geocode.py': {'CachingBilingualGeocoder.address_for self._store.put': 1},
 'infra/google/auth.py': {'GoogleCredentials._refresh client.stream': 1},
 'infra/google/cloud_auth.py': {'GoogleCloudCredentials._mint client.stream': 1},
 # Asks Telegram who signed in: a browser's code against a token, and the keys that prove it.
 'infra/telegram_sign_in.py': {'TelegramSignIn._ask self._session.request method': 1},
 # The same nudge, on the operator's own queue on AWS.
 'infra/work_queue.py': {'QueueNudges._send self._sqs.send_message': 1},
 'infra/image_gen/openai_api_adapter.py': {"OpenAIImageGenerator._send session.post f'{self._url}/{endpoint}'": 1},
 'infra/image_gen/openai_codex_adapter.py': {"OpenAICodexImageGenerator._post session.post f'{self._url}/{endpoint}'": 1},
 'infra/image_gen/openai_codex_oauth.py': {'OpenAICodexOAuth._exchange session.post self._token_url': 1,
                                           "device_flow_login session.post f'{accounts}/deviceauth/token'": 1,
                                           "device_flow_login session.post f'{accounts}/deviceauth/usercode'": 1,
                                           "device_flow_login session.post f'{base}/oauth/token'": 1},
 'infra/image_gen/vertex_adapter.py': {'VertexImageGenerator.generate client.stream': 1},
 'infra/image_gen/xai_adapter.py': {'XaiImageGenerator._ask session.post url': 1},
 'infra/image_gen/xai_oauth.py': {'XaiOAuth._exchange session.post self._token_endpoint': 1,
                                  'device_flow_login session.post device_code_url': 1,
                                  'device_flow_login session.post token_endpoint': 1},
 'infra/life360/client.py': {'Life360Client._authenticate request': 1,
                             'Life360Client._get request': 1,
                             'Life360Client._get_json request': 1,
                             'Life360Client._post_request request': 1},
 'infra/life360/http.py': {'_blocking_request urllib.request.urlopen req': 1},
 'infra/presence_refresh.py': {'HttpLocationRefresher.refresh session.post self._url': 1},
 'infra/routes/http.py': {'post_json session.post url': 1},
 'infra/search/_http.py': {'post_json session.post url': 1},
 'infra/social/accounts_sandbox.py': {'AccountsSandbox._post session.post self._url + path': 1},
 'infra/social/action_client.py': {"InstagramSocialActionAdapter._post session.post f'{self._base_url}{path}'": 1},
 'infra/social/bridge_client.py': {"OpenCliBridgeClient._read session.post f'{self._bridge_url}/read'": 1},
 'infra/social/bridge_server.py': {'_spawn_opencli asyncio.create_subprocess_exec': 1},
 'infra/social/session_probe/alerts.py': {'FanOutSink.send s.send': 1},
 'infra/social/session_probe/probe.py': {'Probe._emit_alerts self._sink.send': 2},
 'infra/social/session_probe/runner.py': {'subprocess_runner subprocess.run': 1},
 'infra/social/summons_client.py': {'InstagramSummonsClient._call session.request method': 1},
 'infra/social/write_backend.py': {'InstagramSessionWriteBackend._call session.request method': 1},
 'infra/speech.py': {'SenseVoiceTranscriber.transcribe session.post self._url': 1},
 'infra/sql/activity.py': {'SqlActivityStore.retire_unlinked sa.delete HEAD': 1},
 'infra/sql/aggregate_writes.py': {'AggregateWrites.discard_rows sa.delete table': 1},
 # A sealed credential of Nora's own store is replaced or removed, with its record, in one transaction.
 'infra/sql/credentials.py': {'CredentialCustody.replace_credential sa.delete CREDENTIAL': 1,
                              'CredentialCustody.remove_credential sa.delete CREDENTIAL': 1},
 # A change notice is queued on the document write's own transaction, part of that act.
 'infra/sql/connections.py': {'ConnectionDesk.say_at_host sa.delete HOST_CONNECTION': 1},
 'infra/sql/compute_jobs.py': {'SqlComputeJobStore.release sa.delete COMPUTE_JOB_LEASE': 1,
                              'SqlComputeJobStore.mark sa.delete COMPUTE_JOB_LEASE': 1,
                              'SqlComputeJobStore._sweep sa.delete COMPUTE_JOB_LEASE': 1},
 'infra/sql/documents.py': {'SqlDocumentStore.add_revision sa.insert DOCUMENT_REVISION': 1,
                            'SqlDocumentStore.add_revision publish': 1,
                            'SqlDocumentStore.change_state sa.insert DOCUMENT_STATE': 1,
                            'SqlDocumentStore.change_state publish': 1,
                            'SqlDocumentStore.create sa.insert DOCUMENTS': 1,
                            'SqlDocumentStore.create sa.insert DOCUMENT_REVISION': 1,
                            'SqlDocumentStore.create publish': 1},
 'infra/sql/item_retention.py': {'_expire_readings sa.delete SOURCE_HEALTH': 1,
                                 '_expire_readings sa.delete SOURCE_HEALTH_STRETCH': 1,
                                 'tombstone_items sa.delete table': 1},
 # Notices in Nora's own change feed, on the writer's transaction.
 'infra/sql/attachment_notices.py': {'_tell publish': 1},
 'infra/sql/computer_exports.py': {'SqlComputerExportStore.record publish': 1},
 'infra/sql/gallery_notices.py': {'tell_media publish': 1},
 'infra/sql/graph_entry_about.py': {'_about_relation sa.delete LEGACY_RELATION_EVIDENCE': 1},
 # Derived state is replaced by the declared replay bootstrap and private restore jobs.
 'infra/sql/graph_replay_prepare.py': {'_ready_unit sa.delete GRAPH_REPLAY_READY_INPUT': 1,
                                      '_ready_unit sa.delete GRAPH_REPLAY_UNKNOWN_INPUT': 1},
 'infra/sql/graph_revocations.py': {'install_revocations_in sa.delete GRAPH_RESTORE_REVOCATION': 1,
                                   'install_revocations_in sa.delete GRAPH_SEARCH': 2},
 'infra/sql/history.py': {'append_only_as_of conn.stream': 1, 'as_of conn.stream': 1},
 'memory/adapters/query_engine_matches.py': {'_told read._conn.stream': 1},
 'subject/window_presence.py': {'_arrival_seen conn.stream': 1},
 'infra/sql/memory_index.py': {'_delete sa.delete MEMORY_NODE': 1,
                               '_delete_edges sa.delete MEMORY_EDGE': 1,
                               '_drop_episodes sa.delete MEMORY_NODE': 1,
                               '_drop_orphan_hubs sa.delete MEMORY_NODE': 1,
                               '_guarded sa.delete MEMORY_PROJECTION_QUEUE': 1,
                               'apply_index_image sa.delete MEMORY_EDGE': 1,
                               'apply_index_image sa.delete MEMORY_NODE': 1,
                               'apply_index_image sa.delete MEMORY_PROJECTION_QUEUE': 1},
 'infra/sql/music_queue.py': {'SqlMusicQueueStore._clear sa.delete MUSIC_QUEUE': 1,
                              'SqlMusicQueueStore._enqueue sa.insert MUSIC_QUEUE': 1,
                              'SqlMusicQueueStore._move_to_front sa.update MUSIC_QUEUE': 2,
                              'SqlMusicQueueStore._pop_next sa.delete MUSIC_QUEUE': 1},
 'infra/sql/music_session.py': {'SqlMusicSessionStore.delete sa.delete MUSIC_SESSION': 1},
 'infra/sql/managed_client_sign_ins.py': {'SqlClientSignIns.announce_client_sign_ins publish': 1},
 'infra/sql/observation_heads.py': {'SqlObservationHeadWriter._retire sa.delete ST': 1},
 'infra/sql/old_index.py': {'_drop sa.delete MEMORY_EDGE': 1,
                              '_drop sa.delete MEMORY_NODE': 1,
                              '_drop_unnamed sa.delete MEMORY_NODE': 1},
 'infra/sql/presence.py': {'PresenceStore._write_place_heads sa.delete table': 1,
                               'PresenceStore.prune sa.delete PRESENCE_FIXES': 1,
                               # A place's change notice is queued on the change's transaction.
                               'PresenceStore.replace_places publish': 1},
 # A nudge is no act: it ends a loop's pause and says only that recorded work waits.
 'domain/work_nudges.py': {'send_nudge nudges.send': 1},
 # The one write of the resource registry: it records its operation in the same transaction, on
 # which the change notice of each changed place is queued.
 'infra/sql/registry_rows.py': {'SqlRegistryTransaction.let_room_go sa.delete PLATFORM_ADDRESS': 1,
                                'SqlRegistryTransaction.let_room_go sa.delete TOOL_PERMIT': 1,
                                'SqlRegistryTransaction.write_registry sa.delete table': 1,
                                'SqlRegistryTransaction.announce publish': 1},
 # A hold is no act: who holds a room, a unit's reflection or an identity, and until when.
 'infra/sql/room_holds.py': {'SqlRoomHolds.release sa.delete table': 1},
 # A portal line's change notice is queued on the line's own transaction, part of that act.
 'infra/sql/record_insert.py': {'publish_portal_line publish': 1},
 'infra/sql/settings.py': {'put_setting sa.delete SETTING': 1},
 'infra/sql/spoken_lines.py': {'settle_line_in publish': 1},
 'infra/sql/bridge_store.py': {'_tell_of_turns publish': 1},
 # So are a link request's, on the write of each step.
 'infra/sql/account_links.py': {'_tell_both publish': 1},
 # Hands on the one send the deliverer makes of a link notice, and keeps its answer.
 'app/link_notices.py': {'_Heard.send self._adapter.send': 1},
 'infra/sql/changes.py': {'publish_alone publish': 1},
 'infra/sql/snapshot_at.py': {'_copy_history src.stream': 1},
 'infra/sql/stimuli.py': {'SqlStimulusStore.record_outcome sa.delete STIMULUS_PENDING': 1,
                          'SqlStimulusStore.record_wake sa.delete STIMULUS_PENDING': 1,
                          'SqlStimulusStore.retract sa.delete STIMULUS_PENDING': 1,
                          'SqlStimulusStore.retract_self sa.delete STIMULUS_PENDING': 1},
 'infra/sql/tag_debounce.py': {'SqlTagDebounceStore.prune_before sa.delete TAG_DEBOUNCE_STATE': 1},
 'infra/sql/prices.py': {'_store sa.delete MODEL_PRICE': 2},
 'infra/sql/usage.py': {'SqlUsage.prune_all sa.delete MODEL_CALL': 1},
 'infra/transit/catalogue.py': {'get_text session.post url': 1},
 'infra/tts.py': {"MiniMaxTtsSpeaker._attempt client.post host + '/v1/t2a_v2'": 1},
 'infra/tts_vertex.py': {'VertexTtsSpeaker.speak client.stream': 1},
 'infra/video_gen.py': {'MiniMaxVideoBackend._fetch_clip client.stream': 1,
                        "MiniMaxVideoBackend.start client.post f'{self._host}/v2/video_generation'": 1},
 'infra/video_refs.py': {'_run asyncio.create_subprocess_exec': 1},
 'infra/vision/cache.py': {'VisionCache.aget self.put key': 1,
                           'VisionCache.aput self.put key': 1},
 'infra/vision/preprocess.py': {'_run asyncio.create_subprocess_exec': 1,
                                '_run_video asyncio.create_subprocess_exec': 1},
 'infra/voice/http_controller.py': {'VoiceControllerClient._call session.request method': 1},
 'ingest/stages/media.py': {'_take blobs.put': 1},
 'ingest/stickers.py': {'StickerReader._read self._blobs.put': 1},
 # Reads faces from a picture; the service keeps nothing.
 # Learns apart in a child of this process, over a pipe.
 'media/adapters/learning_process.py': {
     'LearnApart.__call__ asyncio.create_subprocess_exec': 1},
 'media/adapters/face_finder.py': {'HttpFaceFinder.find_faces session.post self._url': 1},
 # Face references and refusals are rows of Nora's own store; a notice tells their person alone.
 'media/adapters/face_references.py': {'FaceReferenceErasure.erase sa.delete FACE_REFERENCE': 1,
                                       'FaceReferenceErasure.erase publish': 1,
                                       'SqlFaceReferences.replace_on sa.delete FACE_REFERENCE': 1,
                                       'SqlFaceReferences.replace_on publish': 1,
                                       'SqlFaceReferences.confirm sa.delete FACE_REFUSAL': 1,
                                       'SqlFaceReferences.confirm sa.delete FACE_REFERENCE': 1,
                                       'SqlFaceReferences.confirm publish': 1,
                                       'SqlFaceReferences.remove sa.delete FACE_REFERENCE': 1,
                                       'SqlFaceReferences.remove publish': 1,
                                       'SqlFaceReferences.refuse sa.delete FACE_REFERENCE': 1,
                                       'SqlFaceReferences.refuse publish': 1,
                                       'SqlFaceReferences._refuse sa.delete FACE_REFERENCE': 1},
 # Small copies are Nora's own derived bytes: their rows and their deletion stay in her stores.
 'media/adapters/small_copy_store.py': {'SqlSmallCopies.gone sa.delete SMALL_COPY': 1,
                                        'SqlSmallCopies.let_go sa.delete SMALL_COPY': 1},
 # Decodes one picture or video apart; it writes only its answer.
 'media/adapters/small_copy_maker.py': {'_answer_of asyncio.create_subprocess_exec': 1},
 'media/adapters/small_copy_process.py': {'_tool subprocess.run': 1},
 'media/app/small_copies.py': {'SmallCopies._delete self._blobs.delete': 1,
                               'SmallCopies._make self._blobs.put': 1},
 # Nora's own custody: whose an unsent file is, and the bytes no row names any more.
 'media/adapters/file_uploads.py': {'SqlFileUploads.forget sa.delete FILE_UPLOADS': 1,
                                    'take_files sa.delete FILE_UPLOADS': 1},
 'media/app/file_uploads.py': {'_put_named blobs.put': 1,
                               'LapsedFiles._let_go self._blobs.delete': 1},
 'media/adapters/tools/create.py': {'_image_create__store_blob c.blob_store.put': 1},
 'media/adapters/tools/fetch.py': {'_media_fetch__answer c.video_readings.put': 1},
 # A recorded receipt retires the derived ready members it now covers.
 'memory/adapters/act_store.py': {'SqlActStore.settle_pass sa.delete PENDING_PASS_STIMULUS': 1,
                                 'recover_pass_stimuli sa.delete PENDING_PASS_STIMULUS': 1},
 'memory/adapters/replay_receipts.py': {'SqlReplayReceipts.record sa.delete GRAPH_REPLAY_READY_INPUT': 1},
 'memory/adapters/stored_row_registration.py': {'SqlStoredRows._register_aggregates PRESENCE_PLACES.delete': 1},
 'music/adapters/sound.py': {'SourceSounds._encode asyncio.create_subprocess_exec': 1,
                              'SourceSounds._plays_as_is asyncio.create_subprocess_exec': 1},
 # A person's place: the change and its notice are the operation's own transaction.
 'location/adapters/place_store.py': {'SqlPlaceStore._altered sa.delete UNIT_PLACE': 1,
                                      'SqlPlaceStore.alter publish': 1,
                                      'SqlPlaceStore.save publish': 1},
 'music/adapters/store.py': {'_forget_unheard sa.delete MUSIC_SONGS': 1,
                             'SqlMusicStore.finish sa.delete MUSIC_WORK': 1,
                             'SqlMusicStore.keep_sound publish': 1,
                             'SqlMusicStore.keep_sound sa.delete MUSIC_WORK': 1,
                             '_Change._release sa.delete MUSIC_SOUNDS': 1,
                             '_Change._release sa.delete MUSIC_WORK': 1,
                             '_Change.report publish': 1,
                             '_Change.write publish': 1,
                             '_Change.write sa.delete MUSIC_WORK': 1},
 'music/app/fetching.py': {'Fetching._drop self._blobs.delete': 1,
                           'Fetching._sound self._blobs.put': 1},
 'people/adapters/people_in_reach.py': {'SqlPeopleInReach.choose publish': 1},
 # A person's change notice is queued on the transaction that ends their client sign-ins.
 'people/adapters/client_sign_in_endings.py': {'client_sign_ins_ended publish': 1},
 'platform/bridge/calls.py': {'BridgeCalls._call self._session.request method': 1},
 'platform/bridge/intake.py': {'IntakeProducer._post session.post self._submit': 1},
 'platform/discord/adapter.py': {'DiscordAdapter.react self._reactor.react': 1,
                                 'DiscordAdapter.send self._sender.send': 1},
 'platform/discord/bridge_app.py': {'DiscordRestActionService.run bridge._reactor.react': 1,
                                    'DiscordRestActionService.run bridge._sender.send': 1,
                                    'DiscordRestActionService.run channel.typing': 1,
                                    'DiscordRestActionService.run message.edit': 1},
 'platform/discord/bridge_control.py': {'BridgeDiscordAdapter.react self._delegate.react': 1},
 'platform/discord/command_acts.py': {'DiscordCommandActs.denied interaction.response.send_message': 1,
                                      'DiscordCommandActs.respond interaction.followup.send': 1,
                                      'DiscordCommandActs.respond interaction.response.defer': 1,
                                      'DiscordCommandActs.respond interaction.response.edit_message': 1,
                                      'DiscordCommandActs.respond interaction.response.send_message': 1,
                                      'DiscordCommandActs.sync.replace client.http.bulk_upsert_global_commands': 1,
                                      'DiscordCommandActs.sync.replace tree.sync': 1,
                                      'DiscordCommandActs.timeout message.edit': 1},
 'platform/discord/music_commands.py': {'register (command_acts or DiscordCommandActs()).sync': 1},
 'platform/discord/music_manager.py': {'MusicPlayerManager.discard_persisted_session self._session_store.delete guild_id': 1},
 'platform/discord/music_notify.py': {'_send channel.send': 1, 'make_notify._post send': 2},
 'platform/discord/music_player.py': {'MusicPlayer.finish_pending self._session.delete self._guild_id': 1,
                                      'MusicPlayer.stop self._session.delete self._guild_id': 1},
 'platform/discord/react.py': {'DiscordReactor._request session.request method': 1},
 'platform/discord/send.py': {"DiscordSender._post session.post f'{self._base_url}/channels/{post_channel}/messages'": 2},
 'platform/signal/adapter.py': {'SignalAdapter.react self._reactor.react': 1,
                                'SignalAdapter.send self._sender.send': 1},
 'platform/signal/directory.py': {'_rpc session.post url': 1},
 'platform/signal/media.py': {'SignalMediaSource.fetch session.post url': 1},
 'platform/signal/poll.py': {"SignalPolls._rpc session.post f'{self._base_url}/api/v1/rpc'": 1},
 'platform/signal/react.py': {"SignalReactor._rpc session.post f'{self._base_url}/api/v1/rpc'": 1},
 'platform/signal/self_id.py': {'_rpc_batch session.post url': 1},
 'platform/signal/send.py': {"SignalSender._rpc session.post f'{self._base_url}/api/v1/rpc'": 1,
                             'SignalSender.send self.send': 1},
 'platform/telegram/bot_api.py': {'BotApi.call session.post url': 1},
 'social/adapters/tools/web.py': {'_web_fetch__guards c.blob_store.delete': 1,
                                  '_web_fetch__guards c.blob_store.put': 1,
                                  '_web_fetch__guards c.fetched_pages.put': 1},
 'subject/eval_evidence.py': {'revision.git subprocess.check_output': 1},
 'subject/sandbox_index.py': {'_apply_index_image sa.delete GRAPH_SEARCH': 1,
                               'index_sandbox cache.put cache_key': 1},
 'testing/blobs.py': {'FakeBlobStore.take self.put': 1},
 'testing/fakes.py': {'FakeSandboxRuntime.edit self.put': 1,
                      'FakeSandboxRuntime.write_text self.put': 1},
 'testing/signal_daemon.py': {'FakeSignalDaemon.emit self._events.put event': 1},
 'infra/sql/managed_claims.py': {'SqlFirstAccounts.claim_account publish': 1},
 'infra/sql/managed_handoff.py': {'complete_import sa.delete MANAGED_IDENTITY_HOLD': 1},
 'infra/sql/managed_identity.py': {'SqlBindingStore.release_identity_hold publish': 1,
                                   'SqlBindingStore.release_identity_hold sa.delete MANAGED_IDENTITY_HOLD': 1,
                                   'SqlBindingStore.revoke_binding publish': 1},
 'infra/sql/managed_publication.py': {'drop_membership_support sa.delete MANAGED_MEMBERSHIP_SUPPORT': 1,
                                      'retract_membership_support sa.delete MANAGED_MEMBERSHIP_SUPPORT': 1,
                                      '_merge_membership_rows sa.delete MANAGED_MEMBERSHIP': 1,
                                      '_merge_membership_rows sa.delete MANAGED_MEMBERSHIP_SUPPORT': 1,
                                      'consolidate_people sa.delete MANAGED_IDENTITY_HOLD': 1,
                                      'consolidate_people sa.delete MANAGED_SCOPED_NAME': 1,
                                      'consolidate_people sa.delete MANAGED_PERSON': 1},
 # A statement's change notice is queued on its own transaction, and again when it is in force.
 'infra/sql/statement_record.py': {'write_statements publish': 1,
                                   'SqlStatementRecord.tell_in_force publish': 1,
                                   'write_statements sa.delete ACCESS_STATEMENT': 1,
                                   'SqlStatementRecord.clear_blocks sa.delete MANAGED_AUTHORITY_BLOCK': 1},
 'people/app/holder_link.py': {'HolderLinkService._open PendingLink.request operation': 1},
 # What the rows say, brought to the grant store; the operation that changed them is journaled.
 'people/app/registry_steps.py': {'RegistryChanges.in_force self.authority.publish': 1},
 'platform/signal/consent.py': {'SignalLinkDelivery.deliver.send self._sender.send': 1,
                               'SignalLinkDelivery.deliver send': 1},
 'subject/environment.py': {
     'IsolatedServices._start_redis asyncio.create_subprocess_exec': 1,
     # The middleware hands an admitted request to aiohttp's transport.
     'IsolatedServices._guard_aiohttp.request.route send': 1,
 },
 # The eval harness runs cancellable migrations on its own temporary databases.
 'subject/sandbox_trial.py': {'_trim_history sa.delete ROW_HISTORY': 2},
 'subject/sandbox_restore.py': {'_migrate_in_worker asyncio.create_subprocess_exec': 1},
 # The saved-state rewind resets runtime tables on a disposable trial clone.
 'subject/saved_state.py': {
     'rewind_saved_state sa.delete METADATA.tables[table]': 1,
     'rewind_saved_state sa.delete ROW_HISTORY': 1,
     '_prune_event_children sa.delete child': 1,
 },
 # The window replay hides recorded reminder deliveries from a disposable trial clone.
 'subject/window_hide.py': {
     '_delete_deliveries_in sa.delete BRIDGE_ACTION': 1,
     '_delete_deliveries_in sa.delete MESSAGES': 1,
     '_delete_deliveries_in sa.delete ROW_HISTORY': 3,
     '_delete_graph_keys sa.delete EDGE': 1,
     '_delete_graph_keys sa.delete GRAPH_EXCHANGE': 1,
     '_delete_graph_keys sa.delete GRAPH_STIMULUS': 1,
     '_delete_graph_keys sa.delete GRAPH_STIMULUS_CLAIM': 1,
     '_delete_graph_keys sa.delete REGISTRY': 1,
     '_delete_graph_keys sa.delete ROW_HISTORY': 2,
     '_delete_graph_keys sa.delete table': 1,
 },
 **ORY_OWN_RECORDS,
}


def test_every_act_goes_through_the_envelope():
    sources = _read_sources()
    unknown = {name: source.imports - IMPORTED_LIBRARIES for name, source in sources.items()
               if source.imports - IMPORTED_LIBRARIES}
    added = {
        name: dict(source.calls - Counter(KNOWN_CALLS.get(name, {})))
        for name, source in sources.items()
        if source.calls - Counter(KNOWN_CALLS.get(name, {}))
    }
    assert not unknown and not added, (unknown, added)

    claimed = set.union(*(
        source.executors for name, source in sources.items()
        if name != "memory/domain/act_executors.py"
    ))
    assert claimed == set(EXECUTORS)


ENVELOPE_ENTRYPOINTS = {
    "browser.connect": ("infra/computer/browser.py", "connect_browser_cdp", "effects.invoke"),
    "browser.mutation": ("infra/computer/browser.py", "CdpConnection.call", "self._effects.invoke"),
    "browser.stop": ("infra/computer/manager.py", "ScopeBrowserManager._browser_stop_guest",
                     "self._effects.invoke"),
    "bridge.delivery": ("platform/bridge/service.py", "DurableActionService._invoke_action",
                        "self._effects.invoke"),
    "bridge.typing": ("platform/bridge/service.py", "DurableActionService._invoke_action",
                      "self._effects.invoke"),
    "bridge.music": ("platform/discord/bridge_control.py", "BridgeControlClient.music",
                     "self._effects.invoke"),
    "bridge.speech": ("platform/discord/bridge_control.py", "BridgeControlClient.speech",
                      "self._effects.invoke"),
    "computer.dispatch": ("app/computer_task_acts.py", "ComputerTaskActs.start",
                          "self._envelope.invoke"),
    "computer.lifecycle": ("infra/computer/lifecycle.py", "HostLifecycleClient.request",
                           "self._effects.invoke"),
    "computer.run": ("infra/computer/client.py", "ComputerClient._guarded", "self._effects.invoke"),
    "computer.workspace": ("infra/computer/client.py", "ComputerClient._guarded",
                           "self._effects.invoke"),
    "discord.command_denial": ("platform/discord/command_acts.py", "DiscordCommandActs.denied",
                               "self._execute"),
    "discord.command_reply": ("platform/discord/command_acts.py", "DiscordCommandActs.respond",
                              "self._execute"),
    "discord.command_sync": ("platform/discord/command_acts.py", "DiscordCommandActs.sync",
                             "self._execute"),
    "discord.music_notice": ("platform/discord/command_acts.py", "DiscordCommandActs.notice",
                             "self._envelope.perform"),
    "document.write": ("app/documents_service.py", "DocumentService._write", "self._writes.invoke"),
    "mcp.invoke": ("agent/mcp.py", "stream_mounted", "envelope.stream"),
    "music.group": ("music/adapters/chat.py", "GroupMusicInChat._change", "self._effects.invoke"),
    "music.queue": ("infra/sql/music_queue.py", "SqlMusicQueueStore._write", "self._effects.invoke"),
    "platform.otp": ("agent/guards.py", "Deliverer.deliver", "self._delivery_acts.run"),
    "platform.progress": ("engagement/stages/indicate.py", "_react", "acts.run"),
    "platform.poll": ("agent/poll_acts.py", "PollActs.poll", "self._delivery_acts.run"),
    "platform.reaction": ("agent/guards.py", "Deliverer.react", "self._delivery_acts.run"),
    "platform.reply": ("agent/guards.py", "Deliverer.deliver", "self._delivery_acts.run"),
    "platform.vote": ("agent/poll_acts.py", "PollActs.vote", "self._delivery_acts.run"),
    "signal.private_link": ("platform/signal/consent.py", "SignalLinkDelivery.deliver",
                            "self._envelope.perform"),
    "social.action": ("social/app/actions.py", "SocialActionExecutor._execute_act",
                      "envelope.invoke"),
    "subagent.launch": ("app/subagent_backend.py", "SubagentBackend.launch", "self._acts.invoke"),
    "voice.control": ("infra/voice/http_controller.py", "VoiceControllerClient.submit",
                      "self._effects.invoke"),
    "voice.speech": ("infra/voice/http_controller.py", "VoiceControllerClient.submit",
                     "self._effects.invoke"),
}


def test_registered_executors_enter_the_envelope_from_their_production_paths():
    assert set(ENVELOPE_ENTRYPOINTS) == set(EXECUTORS)
    sources = _read_sources()
    for executor, (path, scope, call) in ENVELOPE_ENTRYPOINTS.items():
        assert executor in sources[path].executors, executor
        assert (scope, call) in sources[path].edges, executor


def test_mounted_mcp_invocation_has_one_executor():
    sources = _read_sources()
    streams = {
        f"{name}:{key}"
        for name, source in sources.items()
        for key in source.calls
        if key.endswith(" tool.stream") or key.endswith(".call_tool_async")
    }
    assert streams == {"agent/mcp.py:stream_mounted tool.stream",
                       "agent/live_looks.py:_run tool.stream"}

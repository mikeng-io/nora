"""Share test doubles across suites. Each port double must pass the production contract including
refusals, or stale writes could appear valid. FakeAdapter exposes direct parsing without SSE, but
send and react still require parity. Scripted runners implement a stage protocol. In-memory
claims are atomic only within one loop."""

from nora.testing.blobs import FakeBlobStore
from nora.testing.computer import (
    FakeBrowserRunner,
    FakeBrowserTabStore,
    FakeComputeBackend,
    FakeComputeJobStore,
    FakeComputerEventStore,
    FakeComputerExportStore,
    FakeComputerSessionStore,
    FakeComputerTaskStore,
    FakeScopeEndpoints,
)
from nora.testing.decision_log import (
    DuplicateDecisionError,
    InMemoryDecisionLogStore,
)
from nora.testing.documents import FakeDocumentStore
from nora.testing.eval_backends import (
    BACKED_TOOLS,
    EVAL_CIRCLE_ID,
    CannedPresenceReader,
    CannedRouteSource,
    CannedSearchProvider,
)
from nora.testing.faces import FakeFaceFinder
from nora.testing.fakes import (
    FakeAdapter,
    FakeLinkPreviewSource,
    FakeSandboxRuntime,
    FakeToolCallLogStore,
)
from nora.testing.geo import FakeGeocodeCacheStore, FakeReverseGeocoder
from nora.testing.graph_query_engine import FakeGraphQueryEngine, FakeGraphVersion
from nora.testing.media import (
    FakeMediaDescriptionStore,
    FakeMediaInterpreter,
    FakeMediaObjectStore,
    FakeMediaSource,
    FakeTranscriber,
    FakeVideoReadingStore,
)
from nora.testing.memory_operations import FakeClaim, FakeMemoryOperations
from nora.testing.observations import FakeObservationStore
from nora.testing.online import (
    FakeDiscordPresenceSource,
    FakeSteamPresenceProvider,
    FakeVoicePresenceSource,
)
from nora.testing.platform import HANG, FakePlatformAdapter
from nora.testing.presence import FakePresenceStore
from nora.testing.records import FakeRecordStore, FakeRosterSource, transcript_rows
from nora.testing.scripted_agent import (
    TOOL_CHOICE_FIRST_CALL,
    FakeAgentRunner,
    ScriptedModel,
    ScriptedTurn,
    group_event,
)
from nora.testing.social import (
    FakeInstagramAccountLookup,
    FakeSocialProvider,
    FakeSocialSubjectIndex,
)
from nora.testing.social_actions import (
    FakeRecordedSocialItems,
    FakeSocialActionAdapter,
    InMemoryActStore,
)
from nora.testing.social_stream import FakeSocialSource
from nora.testing.stream_redis import FakeStreamRedis
from nora.testing.summons_ledger import InMemorySummonsLedger

__all__ = [
    "BACKED_TOOLS",
    "EVAL_CIRCLE_ID",
    "HANG",
    "TOOL_CHOICE_FIRST_CALL",
    "CannedPresenceReader",
    "CannedRouteSource",
    "CannedSearchProvider",
    "DuplicateDecisionError",
    "FakeAdapter",
    "FakeAgentRunner",
    "FakeBlobStore",
    "FakeBrowserRunner",
    "FakeBrowserTabStore",
    "FakeClaim",
    "FakeComputeBackend",
    "FakeComputeJobStore",
    "FakeComputerEventStore",
    "FakeComputerExportStore",
    "FakeComputerSessionStore",
    "FakeComputerTaskStore",
    "FakeDiscordPresenceSource",
    "FakeDocumentStore",
    "FakeFaceFinder",
    "FakeGeocodeCacheStore",
    "FakeGraphQueryEngine",
    "FakeGraphVersion",
    "FakeInstagramAccountLookup",
    "FakeLinkPreviewSource",
    "FakeMediaDescriptionStore",
    "FakeMediaInterpreter",
    "FakeMediaObjectStore",
    "FakeMediaSource",
    "FakeMemoryOperations",
    "FakeObservationStore",
    "FakePlatformAdapter",
    "FakePresenceStore",
    "FakeRecordStore",
    "FakeRecordedSocialItems",
    "FakeReverseGeocoder",
    "FakeRosterSource",
    "FakeSandboxRuntime",
    "FakeScopeEndpoints",
    "FakeSocialActionAdapter",
    "FakeSocialProvider",
    "FakeSocialSource",
    "FakeSocialSubjectIndex",
    "FakeSteamPresenceProvider",
    "FakeStreamRedis",
    "FakeToolCallLogStore",
    "FakeTranscriber",
    "FakeVideoReadingStore",
    "FakeVoicePresenceSource",
    "InMemoryActStore",
    "InMemoryDecisionLogStore",
    "InMemorySummonsLedger",
    "ScriptedModel",
    "ScriptedTurn",
    "group_event",
    "transcript_rows",
]

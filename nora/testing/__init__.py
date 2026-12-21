"""Share test doubles across suites. Each port double must pass the production contract including
refusals, or stale writes could appear valid. FakeAdapter exposes direct parsing without SSE, but
send and react still require parity. Scripted runners implement a stage protocol. In-memory
claims are atomic only within one loop."""

from nora.testing.decision_log import (
    DuplicateDecisionError,
    InMemoryDecisionLogStore,
)
from nora.testing.documents import FakeDocumentStore
from nora.testing.eval_backends import (
    BACKED_TOOLS,
    EVAL_CIRCLE_ID,
    CannedParkingProvider,
    CannedPresenceReader,
    CannedRouteSource,
    CannedSearchProvider,
    CannedStreetParkingProvider,
    CannedTransitSource,
    CannedWeatherProvider,
)
from nora.testing.fakes import (
    FakeAdapter,
    FakeBlobStore,
    FakeBrowserRunner,
    FakeBrowserTabStore,
    FakeComputeBackend,
    FakeComputeJobStore,
    FakeComputerEventStore,
    FakeComputerExportStore,
    FakeComputerSessionStore,
    FakeComputerTaskStore,
    FakeGeocodeCacheStore,
    FakeInstagramAccountLookup,
    FakeLinkPreviewSource,
    FakeMediaDescriptionStore,
    FakeMediaInterpreter,
    FakeMediaObjectStore,
    FakeMediaSource,
    FakeRecordStore,
    FakeReverseGeocoder,
    FakeRosterSource,
    FakeSandboxRuntime,
    FakeScopeEndpoints,
    FakeSocialProvider,
    FakeSocialSubjectIndex,
    FakeStreamRedis,
    FakeToolCallLogStore,
    FakeTranscriber,
    FakeVideoReadingStore,
    transcript_rows,
)
from nora.testing.graph_query_engine import FakeGraphQueryEngine, FakeGraphVersion
from nora.testing.memory_operations import FakeClaim, FakeMemoryOperations
from nora.testing.note_store import InMemoryNoteStore
from nora.testing.observations import FakeObservationStore
from nora.testing.online import (
    FakeDiscordPresenceSource,
    FakeSteamPresenceProvider,
    FakeVoicePresenceSource,
)
from nora.testing.platform import HANG, FakePlatformAdapter
from nora.testing.presence import FakePresenceStore
from nora.testing.scripted_agent import (
    TOOL_CHOICE_FIRST_CALL,
    FakeAgentRunner,
    ScriptedModel,
    ScriptedTurn,
    group_event,
    limit_stop_reason,
)
from nora.testing.social_actions import (
    FakeRecordedSocialItems,
    FakeSocialActionAdapter,
    InMemoryActStore,
)
from nora.testing.social_stream import FakeSocialSource
from nora.testing.standing_store import InMemoryStandingStore
from nora.testing.summons_ledger import InMemorySummonsLedger

__all__ = [
    "BACKED_TOOLS",
    "EVAL_CIRCLE_ID",
    "HANG",
    "TOOL_CHOICE_FIRST_CALL",
    "CannedParkingProvider",
    "CannedPresenceReader",
    "CannedRouteSource",
    "CannedSearchProvider",
    "CannedStreetParkingProvider",
    "CannedTransitSource",
    "CannedWeatherProvider",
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
    "InMemoryNoteStore",
    "InMemoryStandingStore",
    "InMemorySummonsLedger",
    "ScriptedModel",
    "ScriptedTurn",
    "group_event",
    "limit_stop_reason",
    "transcript_rows",
]

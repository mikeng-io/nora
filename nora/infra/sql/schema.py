"""PostgreSQL table metadata facade re-exporting every `schema_*` domain module. Epoch
milliseconds overflow INT4, so timestamps use INT8. BY DEFAULT identity permits explicit
IDs on bulk load; reseed the sequence above the imported maximum. Keep expression indexes
and triggers aligned with migrations because Alembic cannot compare them all."""

from __future__ import annotations

from nora.infra.sql.metadata import METADATA as METADATA
from nora.infra.sql.schema_audit_log import AUDIT_LOG as AUDIT_LOG
from nora.infra.sql.schema_bridge import (
    BRIDGE_ACTION as BRIDGE_ACTION,
)
from nora.infra.sql.schema_bridge import (
    BRIDGE_EVENT as BRIDGE_EVENT,
)
from nora.infra.sql.schema_bridge import (
    BRIDGE_EVENT_ALIAS as BRIDGE_EVENT_ALIAS,
)
from nora.infra.sql.schema_bridge import (
    BRIDGE_WORK as BRIDGE_WORK,
)
from nora.infra.sql.schema_bridge import (
    IDX_PLATFORM_OBJECT_STATE_ROOM as IDX_PLATFORM_OBJECT_STATE_ROOM,
)
from nora.infra.sql.schema_bridge import (
    PLATFORM_OBJECT_STATE as PLATFORM_OBJECT_STATE,
)
from nora.infra.sql.schema_computer import (
    BROWSER_TASKS as BROWSER_TASKS,
)
from nora.infra.sql.schema_computer import (
    COMPUTER_EVENTS as COMPUTER_EVENTS,
)
from nora.infra.sql.schema_computer import (
    COMPUTER_EXPORTS as COMPUTER_EXPORTS,
)
from nora.infra.sql.schema_computer import (
    COMPUTER_SESSIONS as COMPUTER_SESSIONS,
)
from nora.infra.sql.schema_computer import (
    COMPUTER_TASKS as COMPUTER_TASKS,
)
from nora.infra.sql.schema_computer import (
    IDX_BROWSER_TASKS_OPEN as IDX_BROWSER_TASKS_OPEN,
)
from nora.infra.sql.schema_computer import (
    IDX_COMPUTER_EVENTS_CONV_TS as IDX_COMPUTER_EVENTS_CONV_TS,
)
from nora.infra.sql.schema_computer import (
    IDX_COMPUTER_EVENTS_SESSION_TS as IDX_COMPUTER_EVENTS_SESSION_TS,
)
from nora.infra.sql.schema_computer import (
    IDX_COMPUTER_EXPORTS_ARTIFACT as IDX_COMPUTER_EXPORTS_ARTIFACT,
)
from nora.infra.sql.schema_computer import (
    IDX_COMPUTER_EXPORTS_ROOM as IDX_COMPUTER_EXPORTS_ROOM,
)
from nora.infra.sql.schema_computer import (
    IDX_COMPUTER_SESSIONS_ROOM as IDX_COMPUTER_SESSIONS_ROOM,
)
from nora.infra.sql.schema_computer import (
    IDX_COMPUTER_TASKS_OPEN as IDX_COMPUTER_TASKS_OPEN,
)
from nora.infra.sql.schema_computer import (
    UQ_COMPUTER_SESSIONS_OPEN_SCOPE as UQ_COMPUTER_SESSIONS_OPEN_SCOPE,
)
from nora.infra.sql.schema_documents import (
    DOCUMENT_OPERATION as DOCUMENT_OPERATION,
)
from nora.infra.sql.schema_documents import (
    DOCUMENT_REVISION as DOCUMENT_REVISION,
)
from nora.infra.sql.schema_documents import (
    DOCUMENT_STATE as DOCUMENT_STATE,
)
from nora.infra.sql.schema_documents import (
    DOCUMENTS as DOCUMENTS,
)
from nora.infra.sql.schema_documents import (
    IDX_DOCUMENT_STATE_LATEST as IDX_DOCUMENT_STATE_LATEST,
)
from nora.infra.sql.schema_documents import (
    IDX_DOCUMENTS_CREATOR as IDX_DOCUMENTS_CREATOR,
)
from nora.infra.sql.schema_documents import (
    IDX_DOCUMENTS_ROOM as IDX_DOCUMENTS_ROOM,
)
from nora.infra.sql.schema_drafts import DRAFTS as DRAFTS
from nora.infra.sql.schema_file_uploads import FILE_UPLOADS as FILE_UPLOADS
from nora.infra.sql.schema_gallery import SMALL_COPY as SMALL_COPY
from nora.infra.sql.schema_group_music import MUSIC_LISTS as MUSIC_LISTS
from nora.infra.sql.schema_managed import (
    MANAGED_LINK_DECISION as MANAGED_LINK_DECISION,
)
from nora.infra.sql.schema_managed import (
    MANAGED_LINK_DELIVERY as MANAGED_LINK_DELIVERY,
)
from nora.infra.sql.schema_managed import (
    MANAGED_LINK_REQUEST as MANAGED_LINK_REQUEST,
)
from nora.infra.sql.schema_memory_operation import MEMORY_OPERATION as MEMORY_OPERATION
from nora.infra.sql.schema_messages import (
    IDX_CONV_TS as IDX_CONV_TS,
)
from nora.infra.sql.schema_messages import (
    IDX_IS_NORA as IDX_IS_NORA,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGE_DELETE_MESSAGE as IDX_MESSAGE_DELETE_MESSAGE,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGE_EDIT_MESSAGE_TS as IDX_MESSAGE_EDIT_MESSAGE_TS,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGE_REACTION_MESSAGE as IDX_MESSAGE_REACTION_MESSAGE,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGES_BODY_TRGM as IDX_MESSAGES_BODY_TRGM,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGES_CONV_PLATFORM_ID as IDX_MESSAGES_CONV_PLATFORM_ID,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGES_DIRECT_OWNER as IDX_MESSAGES_DIRECT_OWNER,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGES_DREAM_LAG as IDX_MESSAGES_DREAM_LAG,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGES_ROOM_KIND as IDX_MESSAGES_ROOM_KIND,
)
from nora.infra.sql.schema_messages import (
    IDX_MESSAGES_UNOWNED_DIRECT as IDX_MESSAGES_UNOWNED_DIRECT,
)
from nora.infra.sql.schema_messages import (
    MESSAGE_DELETE as MESSAGE_DELETE,
)
from nora.infra.sql.schema_messages import (
    MESSAGE_EDIT as MESSAGE_EDIT,
)
from nora.infra.sql.schema_messages import (
    MESSAGE_REACTION as MESSAGE_REACTION,
)
from nora.infra.sql.schema_messages import (
    MESSAGES as MESSAGES,
)
from nora.infra.sql.schema_messages import (
    UQ_MESSAGES_PORTAL_OPERATION as UQ_MESSAGES_PORTAL_OPERATION,
)
from nora.infra.sql.schema_notified_devices import NOTIFIED_DEVICE as NOTIFIED_DEVICE
from nora.infra.sql.schema_notified_devices import (
    NOTIFIED_DEVICE_OPERATION as NOTIFIED_DEVICE_OPERATION,
)
from nora.infra.sql.schema_notified_devices import PORTAL_OPEN as PORTAL_OPEN
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_OBJECT as IDX_PLATFORM_OBSERVATION_OBJECT,
)
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_PICK as IDX_PLATFORM_OBSERVATION_PICK,
)
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_TARGET as IDX_PLATFORM_OBSERVATION_TARGET,
)
from nora.infra.sql.schema_observation import (
    IDX_PLATFORM_OBSERVATION_UNRESOLVED as IDX_PLATFORM_OBSERVATION_UNRESOLVED,
)
from nora.infra.sql.schema_observation import (
    PLATFORM_OBSERVATION as PLATFORM_OBSERVATION,
)
from nora.infra.sql.schema_otp import (
    IDX_OTP_CHALLENGE_PERSON as IDX_OTP_CHALLENGE_PERSON,
)
from nora.infra.sql.schema_otp import (
    IDX_OTP_CHALLENGE_WAITING as IDX_OTP_CHALLENGE_WAITING,
)
from nora.infra.sql.schema_otp import (
    OTP_ATTEMPT as OTP_ATTEMPT,
)
from nora.infra.sql.schema_otp import (
    OTP_CHALLENGE as OTP_CHALLENGE,
)
from nora.infra.sql.schema_otp import (
    OTP_CLAIM as OTP_CLAIM,
)
from nora.infra.sql.schema_otp import (
    UQ_OTP_ATTEMPT_OK as UQ_OTP_ATTEMPT_OK,
)
from nora.infra.sql.schema_presence import (
    ANALYTICS_WATERMARK as ANALYTICS_WATERMARK,
)
from nora.infra.sql.schema_presence import (
    GEOCODE_CACHE as GEOCODE_CACHE,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_CORRIDORS_BUILD_SUBJECT as IDX_PRESENCE_CORRIDORS_BUILD_SUBJECT,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_CORRIDORS_SUBJECT as IDX_PRESENCE_CORRIDORS_SUBJECT,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_DERIVED_PLACES_BUILD_SUBJECT as IDX_PRESENCE_DERIVED_PLACES_BUILD_SUBJECT,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_DERIVED_PLACES_SUBJECT_KIND as IDX_PRESENCE_DERIVED_PLACES_SUBJECT_KIND,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_MEMBER_TS as IDX_PRESENCE_MEMBER_TS,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_PERSON_RECORDED as IDX_PRESENCE_PERSON_RECORDED,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_PERSON_TS as IDX_PRESENCE_PERSON_TS,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_STAYS_BUILD_SUBJECT as IDX_PRESENCE_STAYS_BUILD_SUBJECT,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_STAYS_PLACE as IDX_PRESENCE_STAYS_PLACE,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_STAYS_SUBJECT_TS as IDX_PRESENCE_STAYS_SUBJECT_TS,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_TRIPS_BUILD_SUBJECT as IDX_PRESENCE_TRIPS_BUILD_SUBJECT,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_TRIPS_CORRIDOR as IDX_PRESENCE_TRIPS_CORRIDOR,
)
from nora.infra.sql.schema_presence import (
    IDX_PRESENCE_TRIPS_SUBJECT_STARTED as IDX_PRESENCE_TRIPS_SUBJECT_STARTED,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_CORRIDORS as PRESENCE_CORRIDORS,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_DERIVED_PLACES as PRESENCE_DERIVED_PLACES,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_FIXES as PRESENCE_FIXES,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_OCCUPANCY as PRESENCE_OCCUPANCY,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_PLACE_RHYTHM as PRESENCE_PLACE_RHYTHM,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_PLACES as PRESENCE_PLACES,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_STAYS as PRESENCE_STAYS,
)
from nora.infra.sql.schema_presence import (
    PRESENCE_TRIPS as PRESENCE_TRIPS,
)
from nora.infra.sql.schema_recognition import FACE_OPERATION as FACE_OPERATION
from nora.infra.sql.schema_recognition import FACE_REFERENCE as FACE_REFERENCE
from nora.infra.sql.schema_recognition import FACE_REFUSAL as FACE_REFUSAL
from nora.infra.sql.schema_recognition import FACE_WEIGHED as FACE_WEIGHED
from nora.infra.sql.schema_recognition import PERSON_CONSENT as PERSON_CONSENT
from nora.infra.sql.schema_registry import RESOURCE as RESOURCE
from nora.infra.sql.schema_revisions import (
    ASSESS_REPORT as ASSESS_REPORT,
)
from nora.infra.sql.schema_revisions import (
    CONFIG_REVISION as CONFIG_REVISION,
)
from nora.infra.sql.schema_revisions import (
    DEPLOY_REVISION as DEPLOY_REVISION,
)
from nora.infra.sql.schema_revisions import (
    DOCTRINE_REVISION as DOCTRINE_REVISION,
)
from nora.infra.sql.schema_revisions import (
    IDX_ASSESS_REPORT_KIND_RUN as IDX_ASSESS_REPORT_KIND_RUN,
)
from nora.infra.sql.schema_revisions import (
    IDX_CONFIG_REVISION_FILE_LOADED as IDX_CONFIG_REVISION_FILE_LOADED,
)
from nora.infra.sql.schema_revisions import (
    IDX_DOCTRINE_REVISION_CORPUS_LOADED as IDX_DOCTRINE_REVISION_CORPUS_LOADED,
)
from nora.infra.sql.schema_revisions import (
    IDX_ROW_HISTORY_KEY as IDX_ROW_HISTORY_KEY,
)
from nora.infra.sql.schema_revisions import (
    IDX_ROW_HISTORY_OPEN as IDX_ROW_HISTORY_OPEN,
)
from nora.infra.sql.schema_revisions import (
    IDX_ROW_HISTORY_TABLE_RECORDED as IDX_ROW_HISTORY_TABLE_RECORDED,
)
from nora.infra.sql.schema_revisions import (
    IDX_SELF_TENSION_UNIT as IDX_SELF_TENSION_UNIT,
)
from nora.infra.sql.schema_revisions import (
    REVISION_BLOB as REVISION_BLOB,
)
from nora.infra.sql.schema_revisions import (
    ROW_HISTORY as ROW_HISTORY,
)
from nora.infra.sql.schema_revisions import (
    SELF_TENSION as SELF_TENSION,
)
from nora.infra.sql.schema_rollup import (
    IDX_ROLLUP_COLOCATION_KEY as IDX_ROLLUP_COLOCATION_KEY,
)
from nora.infra.sql.schema_rollup import (
    IDX_ROLLUP_DAYBOOK_KEY as IDX_ROLLUP_DAYBOOK_KEY,
)
from nora.infra.sql.schema_rollup import (
    IDX_ROLLUP_OUTING_KEY as IDX_ROLLUP_OUTING_KEY,
)
from nora.infra.sql.schema_rollup import (
    IDX_ROLLUP_RESPONSE_KEY as IDX_ROLLUP_RESPONSE_KEY,
)
from nora.infra.sql.schema_rollup import (
    IDX_ROLLUP_TIE_KEY as IDX_ROLLUP_TIE_KEY,
)
from nora.infra.sql.schema_rollup import (
    ROLLUP_BUILD as ROLLUP_BUILD,
)
from nora.infra.sql.schema_rollup import (
    ROLLUP_COLOCATION as ROLLUP_COLOCATION,
)
from nora.infra.sql.schema_rollup import (
    ROLLUP_DAYBOOK as ROLLUP_DAYBOOK,
)
from nora.infra.sql.schema_rollup import (
    ROLLUP_FOLD_STATE as ROLLUP_FOLD_STATE,
)
from nora.infra.sql.schema_rollup import (
    ROLLUP_OUTING as ROLLUP_OUTING,
)
from nora.infra.sql.schema_rollup import (
    ROLLUP_RESPONSE as ROLLUP_RESPONSE,
)
from nora.infra.sql.schema_rollup import (
    ROLLUP_TIE as ROLLUP_TIE,
)
from nora.infra.sql.schema_rollup import (
    UQ_ROLLUP_BUILD_CURRENT as UQ_ROLLUP_BUILD_CURRENT,
)
from nora.infra.sql.schema_runtime import (
    COMPUTE_JOB_LEASE as COMPUTE_JOB_LEASE,
)
from nora.infra.sql.schema_runtime import (
    COMPUTE_JOBS as COMPUTE_JOBS,
)
from nora.infra.sql.schema_runtime import (
    COMPUTE_JOBS_STATE_IDX as COMPUTE_JOBS_STATE_IDX,
)
from nora.infra.sql.schema_runtime import (
    DECISION_LOG as DECISION_LOG,
)
from nora.infra.sql.schema_runtime import (
    FETCHED_PAGES as FETCHED_PAGES,
)
from nora.infra.sql.schema_runtime import (
    IDX_DECISION_LOG_CONV_TS as IDX_DECISION_LOG_CONV_TS,
)
from nora.infra.sql.schema_runtime import (
    IDX_DECISION_LOG_UNIT_TS as IDX_DECISION_LOG_UNIT_TS,
)
from nora.infra.sql.schema_runtime import (
    IDX_INSTAGRAM_SUMMONS_STATE as IDX_INSTAGRAM_SUMMONS_STATE,
)
from nora.infra.sql.schema_runtime import (
    IDX_REASONING_STRIP_LOG_PATH_TS as IDX_REASONING_STRIP_LOG_PATH_TS,
)
from nora.infra.sql.schema_runtime import (
    IDX_TAG_TRACE_CONVERSATION_CREATED as IDX_TAG_TRACE_CONVERSATION_CREATED,
)
from nora.infra.sql.schema_runtime import (
    IDX_TAG_TRACE_SENT_MESSAGES as IDX_TAG_TRACE_SENT_MESSAGES,
)
from nora.infra.sql.schema_runtime import (
    IDX_TOOL_CALL_LOG_CONV_TS as IDX_TOOL_CALL_LOG_CONV_TS,
)
from nora.infra.sql.schema_runtime import (
    INSTAGRAM_SUMMONS as INSTAGRAM_SUMMONS,
)
from nora.infra.sql.schema_runtime import (
    MEDIA_OBJECTS as MEDIA_OBJECTS,
)
from nora.infra.sql.schema_runtime import (
    MUSIC_QUEUE as MUSIC_QUEUE,
)
from nora.infra.sql.schema_runtime import (
    MUSIC_SESSION as MUSIC_SESSION,
)
from nora.infra.sql.schema_runtime import (
    REASONING_STRIP_LOG as REASONING_STRIP_LOG,
)
from nora.infra.sql.schema_runtime import (
    ROOM_HOLD as ROOM_HOLD,
)
from nora.infra.sql.schema_runtime import (
    STICKER_INDEX as STICKER_INDEX,
)
from nora.infra.sql.schema_runtime import (
    TAG_DEBOUNCE_STATE as TAG_DEBOUNCE_STATE,
)
from nora.infra.sql.schema_runtime import (
    TAG_TRACE as TAG_TRACE,
)
from nora.infra.sql.schema_runtime import (
    TOOL_CALL_LOG as TOOL_CALL_LOG,
)
from nora.infra.sql.schema_runtime import (
    VIDEO_READINGS as VIDEO_READINGS,
)
from nora.infra.sql.schema_runtime import (
    WORK_HOLD as WORK_HOLD,
)
from nora.infra.sql.schema_social import (
    BLOB_TOMBSTONE as BLOB_TOMBSTONE,
)
from nora.infra.sql.schema_social import (
    IDX_BLOB_TOMBSTONE_SHA as IDX_BLOB_TOMBSTONE_SHA,
)
from nora.infra.sql.schema_social import (
    IDX_SOCIAL_ITEM_COUNT_ITEM as IDX_SOCIAL_ITEM_COUNT_ITEM,
)
from nora.infra.sql.schema_social import (
    IDX_SOCIAL_ITEM_PERSON as IDX_SOCIAL_ITEM_PERSON,
)
from nora.infra.sql.schema_social import (
    IDX_SOCIAL_ITEM_READ as IDX_SOCIAL_ITEM_READ,
)
from nora.infra.sql.schema_social import (
    IDX_SOCIAL_ITEM_STATE_ITEM as IDX_SOCIAL_ITEM_STATE_ITEM,
)
from nora.infra.sql.schema_social import (
    IDX_SOCIAL_PERCEPTION_AT as IDX_SOCIAL_PERCEPTION_AT,
)
from nora.infra.sql.schema_social import (
    IDX_SOCIAL_PERCEPTION_ITEM as IDX_SOCIAL_PERCEPTION_ITEM,
)
from nora.infra.sql.schema_social import (
    IDX_SOCIAL_POLL_PERSON as IDX_SOCIAL_POLL_PERSON,
)
from nora.infra.sql.schema_social import (
    SOCIAL_ITEM as SOCIAL_ITEM,
)
from nora.infra.sql.schema_social import (
    SOCIAL_ITEM_COUNT as SOCIAL_ITEM_COUNT,
)
from nora.infra.sql.schema_social import (
    SOCIAL_ITEM_STATE as SOCIAL_ITEM_STATE,
)
from nora.infra.sql.schema_social import (
    SOCIAL_PERCEPTION as SOCIAL_PERCEPTION,
)
from nora.infra.sql.schema_social import (
    SOCIAL_POLL as SOCIAL_POLL,
)
from nora.infra.sql.schema_source_health import SOURCE_HEALTH as SOURCE_HEALTH
from nora.infra.sql.schema_unit_place import PLACE_OPERATION as PLACE_OPERATION
from nora.infra.sql.schema_unit_place import UNIT_PLACE as UNIT_PLACE
from nora.infra.sql.schema_usage import MODEL_CALL as MODEL_CALL

#: Qwen3-VL-Embedding-2B's width, and the leading slice the HNSW index holds.
EMBEDDING_DIMENSIONS = 2048
EMBEDDING_INDEXED_DIMENSIONS = 256

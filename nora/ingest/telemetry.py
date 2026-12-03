"""Measurements shared by the producers of stimuli."""

from opentelemetry.metrics import get_meter

INGEST_STIMULUS = get_meter(__name__).create_counter("nora.ingest.stimulus")

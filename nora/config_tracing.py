"""`[obs.tracing]`: where the traces go."""

from __future__ import annotations

import os
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The one address that takes spans into a log group; it names the region a request is signed for.
XRAY = re.compile(r"https://xray\.([a-z0-9-]+)\.amazonaws\.com/v1/traces")

WORDS_MOVED_BY = "OTEL_SEMCONV_STABILITY_OPT_IN"


class TracingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool
    exporter: Literal["console", "otlp_http", "file"]
    endpoint: str
    # OTLP headers as comma-separated key=value pairs from the named variable; empty sends none.
    headers_env: str = ""
    # For a function on AWS: X-Ray writes the spans to this log group, as the process's own role,
    # and a listener sends what waits before each answer.
    aws_log_group: str = Field(default="", pattern=r"^[A-Za-z0-9._/#-]{0,512}$")

    # Whether the public door traces what the web app's pages tell of themselves, and puts the
    # requests of one page visit into one trace.
    page_visits: bool = False

    @model_validator(mode="after")
    def _check_otlp_endpoint(self) -> TracingConfig:
        if self.exporter == "otlp_http" and not self.endpoint:
            raise ValueError("obs.tracing.endpoint is required when exporter is 'otlp_http'")
        if self.aws_log_group and (
                self.exporter != "otlp_http" or not XRAY.fullmatch(self.endpoint)):
            raise ValueError("obs.tracing.aws_log_group needs exporter = 'otlp_http' and "
                             "endpoint = 'https://xray.REGION.amazonaws.com/v1/traces'")
        # It moves a model call's words from the events, which lose them, into the attributes.
        if self.aws_log_group and "gen_ai" in os.environ.get(WORDS_MOVED_BY, ""):
            raise ValueError(f"obs.tracing.aws_log_group sends no words off the host, so take "
                             f"every gen_ai value out of the variable {WORDS_MOVED_BY}")
        return self

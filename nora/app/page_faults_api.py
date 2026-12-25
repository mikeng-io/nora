"""Route declaration for `system` `page-faults`: a page of the web app says that it broke, in words
of its own out of closed lists, and it is passed on to Sentry where that is switched on."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from nora.domain.api import ContractName
from nora.obs.page_faults import PageFaultSender, open_page_faults
from nora.web.v1 import ReportRoute

if TYPE_CHECKING:
    from nora.config import Config

#: Thirty frames with the longest names take about 4,400 bytes, the rest a few hundred.
_MOST_BYTES = 8192


class PageFaultFrame(BaseModel):
    """One place in the web app's own built files."""

    model_config = ConfigDict(extra="forbid", strict=True)

    file: str = Field(pattern=r"^/assets/[A-Za-z0-9._-]{1,80}\.js$")
    line: int = Field(ge=0, le=999_999)
    column: int = Field(ge=0, le=9_999_999)


class PageFault(BaseModel):
    """That a page broke, and where in the program. It has no room for an error's own words, an
    address, a record's id or a person."""

    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal[
        "Error", "TypeError", "RangeError", "ReferenceError", "SyntaxError", "URIError",
        "AggregateError", "AbortError", "DataCloneError", "HierarchyRequestError",
        "InvalidStateError", "NetworkError", "NotAllowedError", "NotFoundError",
        "NotSupportedError", "OperationError", "QuotaExceededError", "SecurityError",
        "TimeoutError"] = Field(description="JavaScript's own name of it, `Error` for any other.")
    caught_by: Literal["error", "promise", "drawing", "code"]
    page: str = Field(
        max_length=60, pattern=r"^(/|(/\$?[a-z-]+)+)?$",
        description="The page's pattern, such as `/people/$id`; empty where none fits.")
    release: str = Field(pattern=r"^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$")
    browser: Literal[
        "chrome", "safari", "firefox", "edge", "opera", "samsung_internet", "another"]
    browser_version: int | None = Field(
        ge=1, le=999, description="The major number; null for `another`, and only for it.")
    language: Literal["en", "zh-Hant-HK", "zh-Hans"] = Field(
        description="The language the web app is shown in, never the browser's.")
    online: bool
    frames: list[PageFaultFrame] = Field(max_length=30, description="Outermost first.")

    @model_validator(mode="after")
    def _a_known_browser_has_its_version(self) -> Self:
        if (self.browser == "another") != (self.browser_version is None):
            raise ValueError("browser_version is null for `another`, and only for it")
        return self


def page_fault_sender(cfg: Config) -> PageFaultSender | None:
    """What passes page faults on, or None while the settings do not say so."""
    errors = cfg.obs.errors
    return open_page_faults(
        enabled=errors.page_faults, errors_enabled=errors.enabled,
        dsn=cfg.credentials.get(errors.dsn_env, "").strip(), environment=errors.environment)


def page_faults_route(sender: PageFaultSender | None) -> ReportRoute:
    """Declare `system` `page-faults`; without a `sender` each one is let go."""

    def _take(fault: PageFault) -> None:
        if sender is not None:
            sender.send(fault.model_dump())

    return ReportRoute(
        contract=ContractName.SYSTEM, collection="page-faults", stable_name="page_faults",
        summary="Tell Nora that a page of the web app broke.",
        body_type=PageFault, take=_take, max_body_bytes=_MOST_BYTES,
        description="A page of the web app broke. Whoever runs Nora may have these passed on to "
        "Sentry, without who sent it; otherwise it is let go. The answer is the same.",
    )

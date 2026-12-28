"""What a behavioural measurement of the tool routing needs before a case composes."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


def _bind_routing_measurement(args: Any, only: Any) -> None:
    from evals.scenarios import enabled_plugins, selected_cases
    from evals.services import ROUTING_CORPUS
    from nora.subject.recorded_services import RecordedServices

    if not only:
        raise ValueError("behavioral tool_selection requires explicit --case selection")
    if args.run_budget is None:
        raise ValueError("behavioral tool_selection requires an explicit --run-budget")
    if args.judge:
        raise ValueError("behavioral tool_selection admits no judge")
    if args.sample != 1:
        raise ValueError("behavioral tool_selection requires --sample 1")
    # The subject is composed from the deployment's config, so its enabled plugins decide.
    plugins = enabled_plugins(Path(args.deployment_config))
    cases = selected_cases(ROUTING_CORPUS, only=only, plugins=plugins)
    selected = {case.name for case in cases}
    plans = args.service_inputs.corpora.get(ROUTING_CORPUS, {}) if args.service_inputs else {}
    if any(not isinstance(plans.get(name), RecordedServices)
           or plans[name].model_gateway is None for name in selected):
        raise ValueError(
            "behavioral tool_selection requires one gateway recording per selected case")
    if any(isinstance(plan, RecordedServices) and plan.model_gateway is not None
           for name, plan in plans.items() if name not in selected):
        raise ValueError(
            "behavioral tool_selection refuses a gateway recording for an unselected case")


def validate_routing_subject_model(
    plans: dict[str, Any], selected: Any, config_path: Path,
    subject_overrides: dict[str, Any] | None,
) -> str:
    """The `tag` alias composition will use, required on every bound gateway."""
    from nora.subject.obtain import _load_config, validate_subject_overrides

    cfg = _load_config(config_path, require_secrets=False)
    cfg = validate_subject_overrides(
        subject_overrides or {}, base=cfg, context_dir=config_path.parent) or cfg
    _url, _key, alias = cfg.endpoint("tag")
    missing = sorted(
        name for name in selected
        if (gateway := getattr(plans.get(name), "model_gateway", None)) is None
        or alias not in gateway.models
    )
    if missing:
        raise ValueError(
            f"behavioral tool_selection gateway recordings omit the subject model alias "
            f"{alias!r} for {missing}")
    return alias


def validate_routing_selection(
    args: Any, config_path: Path, subject_overrides: dict[str, Any] | None, selected: Any,
) -> str:
    return validate_routing_subject_model(
        args.service_inputs.corpora["tool_selection"], selected, config_path, subject_overrides)


def bind_measurement(args: Any, names: list[str], only: Any) -> None:
    """Bind `args.bound_measurement`, or refuse a claim that the selection and its recordings
    do not carry."""
    from evals.measurement import for_measure
    from evals.services import ROUTING_CORPUS
    from nora.subject.recorded_services import RecordedServices

    measurement = args.bound_measurement = for_measure(getattr(args, "measure", "protocol"))
    if measurement.behavioral:
        if names != [ROUTING_CORPUS]:
            raise ValueError("--measure behavioral requires tool_selection and no other corpus")
        _bind_routing_measurement(args, only)
        return
    plans = args.service_inputs.corpora.get(ROUTING_CORPUS, {}) if args.service_inputs else {}
    if any(isinstance(plan, RecordedServices) and plan.model_gateway is not None
           for plan in plans.values()):
        raise ValueError("routing model gateways require a behavioral tool_selection run")


def grading_selection(args: Any, names: list[str], only: Any) -> dict[str, Any]:
    selection: dict[str, Any] = {
        "corpora": names, "only": sorted(only or ()),
        "sample": args.sample, "judge_samples": args.judge_samples,
    }
    if args.bound_measurement.behavioral:
        selection.update(
            measurement=args.bound_measurement.mode,
            routing_services_sha256=hashlib.sha256(args.service_inputs.raw).hexdigest(),
            routing_budget=args.run_budget,
            routing_input_bytes=args.run_input_bytes,
        )
    return selection

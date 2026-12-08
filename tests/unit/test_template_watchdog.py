"""Host I/O pacing of the eval template writer."""

from evals.template_watchdog import CutPacing
from nora.subject.eval_evidence import read_events
from tests.integration.subject.eval_runner_support import evidence_run


async def test_registration_pacing_resamples_high_io_wait_before_admitting_next_batch(tmp_path):
    samples = iter(((100, 10), (200, 51), (300, 92), (400, 122), (500, 132)))
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    with evidence_run(tmp_path) as evidence:
        pacing = CutPacing(
            evidence=evidence, pause_seconds=600, watch_io=True, batch_pause_seconds=0.5,
            sample=lambda: next(samples), sleep=sleep, clock=lambda: sum(sleeps),
        )
        await pacing.before_registration_batch()
        assert sleeps == []
        await pacing.before_registration_batch()
        assert sleeps == [0.5, 0.5, 0.5]
        await pacing.before_registration_batch()
        assert sleeps == [0.5, 0.5, 0.5, 0.5]
        assert pacing.batch_paced_seconds == 2
    paused, = [row for row in read_events(evidence.path) if row["kind"] == "watchdog.paused"]
    assert paused["stage"] == "registration" and paused["seconds"] == 1

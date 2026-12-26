"""The known answers to the made-up sums, worked out again here, and what is read from a trace."""

import json
import re
import statistics
from datetime import date
from pathlib import Path

from computer_times import by_trace, summary


def _answers() -> dict[str, list[float]]:
    sums = json.loads(Path(__file__).with_name("computer_sums.json").read_text())
    return {each["ask"].split()[0] + " " + each["ask"].split()[1]:
            [float(number) for number in re.findall(r"-?\d+(?:\.\d+)?", each["answer"])]
            for each in sums}


def _minutes(start: str, end: str, pause: int) -> int:
    first, last = (int(at[:2]) * 60 + int(at[3:]) for at in (start, end))
    return (last - first) % 1440 - pause


def _worked_out() -> dict[str, list[float]]:
    ash, bo, kim = 2340 + 84, 187.5 + 3 * 145, 1096.5
    share = (ash + bo + kim) / 3
    rate, months = 0.036 / 12, 84
    payment = 250_000 * rate / (1 - (1 + rate) ** -months)
    values = [12.4, 9.8, 15.1, 22.7, 8.3, 19.9, 14.2, 11.6, 30.5, 13.3, 17.8, 10.9]
    x, y = [1, 2, 3, 4, 5, 6], [2.1, 3.9, 6.2, 7.8, 10.1, 12.2]
    slope, start = statistics.linear_regression(x, y)
    shifts = [_minutes("08:45", "17:20", 45), _minutes("22:10", "06:05", 30),
              _minutes("13:00", "21:35", 60), _minutes("07:55", "12:10", 0)]
    ways = [1] + [0] * 200
    for piece in (1, 2, 5, 10, 20, 50, 100):
        for amount in range(piece, 201):
            ways[amount] += ways[amount - piece]
    held, month = 1500.0, 0
    while held <= 20_000:
        held, month = held * 1.004 + 200, month + 1
    return {
        "Split these": [share, share - bo, share - kim],
        "What is": [sum(n for n in range(1, 5001) if (n % 7 == 0) != (n % 11 == 0))],
        "A loan": [round(payment, 2), round(payment * months - 250_000, 2)],
        "Mean, median": [round(f(values), 3) for f in (
            statistics.mean, statistics.median, statistics.stdev)],
        "Total by": [399.99 - 50, 88 + 210.75, 120.4 + 76.35],
        "How many": [sum(date(year, month, 13).weekday() == 4
                         for year in range(2000, 2025) for month in range(1, 13))],
        "Best straight": [round(start, 4), round(slope, 4),
                          round(statistics.correlation(x, y) ** 2, 4)],
        "Hours between": [part for each in (*shifts, sum(shifts)) for part in divmod(each, 60)],
        "In how": [ways[200]],
        "1,500 grows": [month, round(held, 2)]}


def test_the_known_answers_are_right():
    known, right = _answers(), _worked_out()
    assert known.keys() == right.keys() and len(known) == 10
    for ask, numbers in right.items():
        assert [round(n, 4) for n in numbers] == known[ask], ask


def _span(name: str, start: float, seconds: float, trace: str = "t", **attributes) -> dict:
    return {"traceId": trace, "name": name, "startTimeUnixNano": int(start * 1e9),
            "durationNano": int(seconds * 1e9), "attributes": attributes}


def test_a_trace_tells_the_times_and_the_cents_of_machine_and_model_apart():
    usage = {"gen_ai.usage.input_tokens": 100_000, "gen_ai.usage.cache_read.input_tokens": 60_000,
             "gen_ai.usage.output_tokens": 2_000}
    spans = [
        _span("computer.call", 6, 2, **{"computer.op": "run"}), _span("work", 0, 45),
        _span("chat", 1, 2, **usage), _span("computer.open", 5, 0.8), _span("chat", 9, 3, **usage),
        _span("computer.end", 40, 1), _span("work", 0, 9, trace="without"),
        {"_aws": {}, "Service": "nora", "Operation": "a sum that AWS adds itself"}]
    [(trace, held)] = by_trace(spans).items()
    told = summary(held, (0.3, 0.1, 2.5))
    assert (trace, told["whole_seconds"], told["open_seconds"], told["calls"]) == (
        "t", 45.0, [0.8], ["run 2.0"])
    assert (told["machine_seconds"], told["machine_cents_at_most"]) == (36.0, 0.2546)
    assert (told["model_calls"], told["tokens_in"], told["model_cents"]) == (2, 200_000, 4.6)

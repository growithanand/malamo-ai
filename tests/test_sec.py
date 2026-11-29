from datetime import date

import httpx

from malamo.research import research
from malamo.sec import TICKERS_URL, LiveSecSource


def test_sec_timeout_retries_then_produces_failed_report():
    calls = []

    def timeout(request):
        calls.append(request.url)
        raise httpx.ReadTimeout("timed out", request=request)

    with httpx.Client(transport=httpx.MockTransport(timeout)) as client:
        source = LiveSecSource(client, sleep=lambda _: None)
        report = research("MSFT", source, date(2025, 11, 1), "live")

    assert len(calls) == 3
    assert report.status == "failed"
    assert "timed out after 3 attempts" in report.notes[0]


def test_sec_429_honors_retry_after_and_recovers():
    delays = []
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(200, json={"0": {"ticker": "MSFT", "cik_str": 789019}}),
        ]
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: next(responses))
    ) as client:
        document = LiveSecSource(client, sleep=delays.append).get(TICKERS_URL)

    assert delays[0] == 2
    assert document.data["0"]["ticker"] == "MSFT"
    assert document.source.url == TICKERS_URL


def test_sec_rate_limit_longer_than_budget_does_not_retry_early():
    attempts = []

    def rate_limit(request):
        attempts.append(request)
        return httpx.Response(429, headers={"Retry-After": "120"})

    with httpx.Client(transport=httpx.MockTransport(rate_limit)) as client:
        source = LiveSecSource(client, sleep=lambda _: None)
        report = research("MSFT", source, date(2025, 11, 1), "live")

    assert len(attempts) == 1
    assert report.status == "failed"
    assert "HTTP 429" in report.notes[0]

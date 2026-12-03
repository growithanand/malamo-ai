import gzip
from datetime import date
from pathlib import Path

import httpx
import pytest

from malamo.research import research
from malamo.sec import TICKERS_URL, FixtureSecSource, LiveSecSource, SecError


def test_compressed_fixture_checks_the_uncompressed_bytes(tmp_path):
    fixtures = Path(__file__).parent / "fixtures" / "sec"
    manifest = (fixtures / "manifest.json").read_bytes()
    original = FixtureSecSource(fixtures).get_raw(TICKERS_URL)
    (tmp_path / "manifest.json").write_bytes(manifest)
    archive = tmp_path / "company_tickers.json.gz"
    archive.write_bytes(gzip.compress(original.content, mtime=0))

    source = FixtureSecSource(tmp_path)
    assert source.get_raw(TICKERS_URL) == original

    archive.write_bytes(gzip.compress(b"{}", mtime=0))
    with pytest.raises(SecError, match="checksum mismatch"):
        source.get_raw(TICKERS_URL)
    archive.write_bytes(b"not a gzip archive")
    with pytest.raises(SecError, match="Cannot read the offline snapshot document"):
        source.get_raw(TICKERS_URL)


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

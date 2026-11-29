import httpx
import pytest
import respx
from structlog.testing import capture_logs

from jobman.http.client import (
    HttpClient,
    HttpNotFoundError,
    HttpStatusError,
    HttpTransportError,
    RetryPolicy,
)
from tests_jobman.conftest import CONTACT_URL, WALL_CLOCK, FakeSleep, fake_limiter

URL = "https://api.example.test/v1/items"
GROUP = "example.test"


def test_user_agent_names_product_and_contact_url(http: HttpClient) -> None:
    with respx.mock:
        route = respx.get(URL).respond(json={"ok": True})
        assert http.get_json(URL, host_group=GROUP) == {"ok": True}
    assert route.calls.last.request.headers["User-Agent"] == f"JobMan/0.1 (+{CONTACT_URL})"
    assert http.user_agent == f"JobMan/0.1 (+{CONTACT_URL})"


def test_timeout_is_configured(fake_sleep: FakeSleep) -> None:
    with HttpClient(contact_url=CONTACT_URL, limiter=fake_limiter(fake_sleep), timeout_s=12.5) as client:
        assert client._client.timeout == httpx.Timeout(12.5)


def test_query_params_are_sent(http: HttpClient) -> None:
    with respx.mock:
        route = respx.get(URL, params={"content": "true"}).respond(json=[])
        http.get_json(URL, params={"content": "true"}, host_group=GROUP)
    assert route.call_count == 1


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, 408])
def test_retries_retryable_status_then_succeeds(http: HttpClient, fake_sleep: FakeSleep, status: int) -> None:
    with respx.mock:
        route = respx.get(URL).mock(
            side_effect=[httpx.Response(status), httpx.Response(status), httpx.Response(200, json=[1])]
        )
        assert http.get_json(URL, host_group=GROUP) == [1]
    assert route.call_count == 3
    assert fake_sleep.delays == [2.0, 4.0]
    assert (http.requests, http.errors) == (3, 2)


def test_gives_up_after_max_attempts(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(URL).respond(503)
        with pytest.raises(HttpStatusError) as caught:
            http.get_json(URL, host_group=GROUP)
    assert caught.value.status == 503
    assert route.call_count == 3
    assert len(fake_sleep.delays) == 2
    assert (http.requests, http.errors) == (3, 3)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410])
def test_client_errors_are_not_retried(http: HttpClient, fake_sleep: FakeSleep, status: int) -> None:
    with respx.mock:
        route = respx.get(URL).respond(status)
        with pytest.raises(HttpStatusError) as caught:
            http.get_json(URL, host_group=GROUP)
    assert caught.value.status == status
    assert route.call_count == 1
    assert fake_sleep.delays == []


def test_transport_errors_are_retried(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(URL).mock(side_effect=[httpx.ConnectTimeout("slow"), httpx.Response(200, json={})])
        assert http.get_json(URL, host_group=GROUP) == {}
    assert route.call_count == 2
    assert fake_sleep.delays == [2.0]


def test_transport_errors_exhausted_raise(http: HttpClient) -> None:
    with respx.mock:
        respx.get(URL).mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(HttpTransportError, match="ConnectError"):
            http.get_json(URL, host_group=GROUP)


def test_invalid_json_raises_transport_error(http: HttpClient) -> None:
    with respx.mock:
        respx.get(URL).respond(200, text="<html>maintenance</html>")
        with pytest.raises(HttpTransportError, match="invalid JSON"):
            http.get_json(URL, host_group=GROUP)


def test_backoff_is_full_jitter_and_capped() -> None:
    policy = RetryPolicy(max_attempts=10, base_delay_s=2.0, max_delay_s=60.0)
    assert [policy.delay(n, lambda: 1.0) for n in range(1, 8)] == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]
    assert policy.delay(3, lambda: 0.25) == 2.0
    assert policy.delay(3, lambda: 0.0) == 0.0


def test_reset_counters(http: HttpClient) -> None:
    with respx.mock:
        respx.get(URL).respond(json=[])
        http.get_json(URL, host_group=GROUP)
    http.reset_counters()
    assert (http.requests, http.errors) == (0, 0)


def test_limiter_paces_requests_per_host_group(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        respx.get(URL).respond(json=[])
        for _ in range(3):
            http.get_json(URL, host_group=GROUP)
    assert fake_sleep.delays == [1.0]  # burst 2, then 1 request/s


def test_404_raises_not_found_without_counting_an_error(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock, capture_logs() as logs:
        route = respx.get(URL).respond(404)
        with pytest.raises(HttpNotFoundError) as caught:
            http.get_json(URL, host_group=GROUP)
    assert isinstance(caught.value, HttpStatusError)
    assert caught.value.status == 404
    assert route.call_count == 1
    assert (http.requests, http.errors) == (1, 0)
    assert fake_sleep.delays == []
    assert {"event": "http_not_found", "log_level": "info", "url": URL, "host_group": GROUP} in logs
    assert [entry for entry in logs if entry["log_level"] != "info"] == []


def test_other_client_errors_are_still_counted(http: HttpClient) -> None:
    with respx.mock:
        respx.get(URL).respond(410)
        with pytest.raises(HttpStatusError) as caught:
            http.get_json(URL, host_group=GROUP)
    assert not isinstance(caught.value, HttpNotFoundError)
    assert (http.requests, http.errors) == (1, 1)


@pytest.mark.parametrize("status", [429, 503])
def test_retry_after_seconds_replaces_backoff(http: HttpClient, fake_sleep: FakeSleep, status: int) -> None:
    with respx.mock:
        route = respx.get(URL).mock(
            side_effect=[httpx.Response(status, headers={"Retry-After": "7"}), httpx.Response(200, json=[])]
        )
        assert http.get_json(URL, host_group=GROUP) == []
    assert route.call_count == 2
    assert fake_sleep.delays == [7.0]
    assert (http.requests, http.errors) == (2, 1)


def test_retry_after_http_date(http: HttpClient, fake_sleep: FakeSleep) -> None:
    assert WALL_CLOCK.isoformat() == "2026-11-29T08:00:00+00:00"
    with respx.mock:
        respx.get(URL).mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "Sun, 29 Nov 2026 08:00:10 GMT"}),
                httpx.Response(200, json=[]),
            ]
        )
        http.get_json(URL, host_group=GROUP)
    assert fake_sleep.delays == [10.0]


def test_retry_after_http_date_in_the_past_retries_at_once(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(URL).mock(
            side_effect=[
                httpx.Response(503, headers={"Retry-After": "Sun, 29 Nov 2026 07:59:00 GMT"}),
                httpx.Response(200, json=[]),
            ]
        )
        http.get_json(URL, host_group=GROUP)
    assert route.call_count == 2
    assert fake_sleep.delays == []


@pytest.mark.parametrize("header", ["soon", "-5", "", "1.5", "Sun, 99 Foo 2026"])
def test_retry_after_malformed_falls_back_to_backoff(
    http: HttpClient, fake_sleep: FakeSleep, header: str
) -> None:
    with respx.mock:
        respx.get(URL).mock(
            side_effect=[httpx.Response(429, headers={"Retry-After": header}), httpx.Response(200, json=[])]
        )
        http.get_json(URL, host_group=GROUP)
    assert fake_sleep.delays == [2.0]


def test_retry_after_over_cap_raises_without_waiting(http: HttpClient, fake_sleep: FakeSleep) -> None:
    other = "https://api.example.test/v1/other"
    with respx.mock:
        route = respx.get(URL).respond(429, headers={"Retry-After": "121"})
        respx.get(other).respond(json=[])
        with pytest.raises(HttpStatusError) as caught:
            http.get_json(URL, host_group=GROUP)
        assert caught.value.status == 429
        assert route.call_count == 1
        http.get_json(other, host_group=GROUP)
    assert fake_sleep.delays == []  # no wait, and the group is not blocked either


def test_retry_after_at_cap_is_honoured(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        respx.get(URL).mock(
            side_effect=[httpx.Response(429, headers={"Retry-After": "120"}), httpx.Response(200, json=[])]
        )
        http.get_json(URL, host_group=GROUP)
    assert fake_sleep.delays == [120.0]


def test_retry_after_ignored_on_other_statuses(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        respx.get(URL).mock(
            side_effect=[httpx.Response(500, headers={"Retry-After": "7"}), httpx.Response(200, json=[])]
        )
        http.get_json(URL, host_group=GROUP)
    assert fake_sleep.delays == [2.0]


def test_retry_after_consumes_an_attempt(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(URL).respond(429, headers={"Retry-After": "5"})
        with pytest.raises(HttpStatusError):
            http.get_json(URL, host_group=GROUP)
    assert route.call_count == 3
    assert fake_sleep.delays == [5.0, 5.0]  # the third 429 ends the request instead of waiting
    assert (http.requests, http.errors) == (3, 3)


def test_retry_after_blocks_the_whole_host_group(fake_sleep: FakeSleep) -> None:
    with (
        HttpClient(
            contact_url=CONTACT_URL,
            limiter=fake_limiter(fake_sleep),
            retry=RetryPolicy(max_attempts=1),
            sleep=fake_sleep,
            wall_clock=lambda: WALL_CLOCK,
        ) as client,
        respx.mock,
    ):
        respx.get(URL).respond(429, headers={"Retry-After": "30"})
        respx.get("https://api.example.test/v1/other").respond(json=[])
        respx.get("https://elsewhere.test/v1/items").respond(json=[])
        with pytest.raises(HttpStatusError):
            client.get_json(URL, host_group=GROUP)
        client.get_json("https://elsewhere.test/v1/items", host_group="elsewhere.test")
        assert fake_sleep.delays == []
        client.get_json("https://api.example.test/v1/other", host_group=GROUP)
    assert fake_sleep.delays == [30.0]

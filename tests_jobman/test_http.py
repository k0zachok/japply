import httpx
import pytest
import respx

from jobman.http.client import HttpClient, HttpStatusError, HttpTransportError, RetryPolicy
from tests_jobman.conftest import CONTACT_URL, FakeSleep

URL = "https://api.example.test/v1/items"


def test_user_agent_names_product_and_contact_url(http: HttpClient) -> None:
    with respx.mock:
        route = respx.get(URL).respond(json={"ok": True})
        assert http.get_json(URL) == {"ok": True}
    assert route.calls.last.request.headers["User-Agent"] == f"JobMan/0.1 (+{CONTACT_URL})"
    assert http.user_agent == f"JobMan/0.1 (+{CONTACT_URL})"


def test_timeout_is_configured() -> None:
    with HttpClient(contact_url=CONTACT_URL, timeout_s=12.5) as client:
        assert client._client.timeout == httpx.Timeout(12.5)


def test_query_params_are_sent(http: HttpClient) -> None:
    with respx.mock:
        route = respx.get(URL, params={"content": "true"}).respond(json=[])
        http.get_json(URL, params={"content": "true"})
    assert route.call_count == 1


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, 408])
def test_retries_retryable_status_then_succeeds(http: HttpClient, fake_sleep: FakeSleep, status: int) -> None:
    with respx.mock:
        route = respx.get(URL).mock(
            side_effect=[httpx.Response(status), httpx.Response(status), httpx.Response(200, json=[1])]
        )
        assert http.get_json(URL) == [1]
    assert route.call_count == 3
    assert fake_sleep.delays == [2.0, 4.0]
    assert (http.requests, http.errors) == (3, 2)


def test_gives_up_after_max_attempts(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(URL).respond(503)
        with pytest.raises(HttpStatusError) as caught:
            http.get_json(URL)
    assert caught.value.status == 503
    assert route.call_count == 3
    assert len(fake_sleep.delays) == 2
    assert (http.requests, http.errors) == (3, 3)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410])
def test_client_errors_are_not_retried(http: HttpClient, fake_sleep: FakeSleep, status: int) -> None:
    with respx.mock:
        route = respx.get(URL).respond(status)
        with pytest.raises(HttpStatusError) as caught:
            http.get_json(URL)
    assert caught.value.status == status
    assert route.call_count == 1
    assert fake_sleep.delays == []


def test_transport_errors_are_retried(http: HttpClient, fake_sleep: FakeSleep) -> None:
    with respx.mock:
        route = respx.get(URL).mock(side_effect=[httpx.ConnectTimeout("slow"), httpx.Response(200, json={})])
        assert http.get_json(URL) == {}
    assert route.call_count == 2
    assert fake_sleep.delays == [2.0]


def test_transport_errors_exhausted_raise(http: HttpClient) -> None:
    with respx.mock:
        respx.get(URL).mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(HttpTransportError, match="ConnectError"):
            http.get_json(URL)


def test_invalid_json_raises_transport_error(http: HttpClient) -> None:
    with respx.mock:
        respx.get(URL).respond(200, text="<html>maintenance</html>")
        with pytest.raises(HttpTransportError, match="invalid JSON"):
            http.get_json(URL)


def test_backoff_is_full_jitter_and_capped() -> None:
    policy = RetryPolicy(max_attempts=10, base_delay_s=2.0, max_delay_s=60.0)
    assert [policy.delay(n, lambda: 1.0) for n in range(1, 8)] == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]
    assert policy.delay(3, lambda: 0.25) == 2.0
    assert policy.delay(3, lambda: 0.0) == 0.0


def test_reset_counters(http: HttpClient) -> None:
    with respx.mock:
        respx.get(URL).respond(json=[])
        http.get_json(URL)
    http.reset_counters()
    assert (http.requests, http.errors) == (0, 0)

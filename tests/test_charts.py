"""POST /v1/charts and POST /v1/count: contract 1 charts and count, relayed as they are (OctantSpecs contracts/mod-api.md)."""
import pytest

from octantcompass.engine import DBError, EngineUnavailableError, RequestError
from octantcompass.engine.fake import FakeVectorEngine
from octantcompass.schemas import CHARTS_MAX
from test_recommendations import connected


def test_charts_example_and_complete_passthrough(tmp_path, example, engine_example):
    expected = engine_example("charts.output.json")
    expected["future"] = {"untouched": [1, 2]}
    engine = FakeVectorEngine(charts=expected)
    with connected(tmp_path, engine) as (client, headers):
        body = example("charts.request.json")
        response = client.post("/v1/charts", json={**body, "future": True}, headers=headers)
        assert response.status_code == 200
        assert response.json() == expected
        for key, value in example("charts.response.json").items():
            assert response.json()[key] == value
        assert engine.calls[-1] == ("charts", body["hashes"])


def test_charts_takes_upper_case_hashes_and_up_to_the_limit(tmp_path):
    engine = FakeVectorEngine()
    with connected(tmp_path, engine) as (client, headers):
        response = client.post("/v1/charts", json={"hashes": ["ABCDEF" + "0" * 34]}, headers=headers)
        assert response.status_code == 200 and response.json()["unknown"] == ["abcdef" + "0" * 34]
        hashes = [f"{i:040x}" for i in range(CHARTS_MAX)]
        assert client.post("/v1/charts", json={"hashes": hashes}, headers=headers).status_code == 200
        assert engine.calls[-1] == ("charts", hashes)


@pytest.mark.parametrize("body", [
    {}, {"hashes": None}, {"hashes": "a" * 40}, {"hashes": []},
    {"hashes": [f"{i:040x}" for i in range(CHARTS_MAX + 1)]},  # refused, not cut short
    {"hashes": ["a" * 39]}, {"hashes": ["g" * 40]}, {"hashes": [1]},
    {"hashes": ["a" * 40, "A" * 40]},  # the same hash twice, in another case
])
def test_charts_invalid_requests(tmp_path, body):
    engine = FakeVectorEngine()
    with connected(tmp_path, engine) as (client, headers):
        response = client.post("/v1/charts", json=body, headers=headers)
        assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_request"
        assert not any(call[0] == "charts" for call in engine.calls)


def test_count_example_and_complete_passthrough(tmp_path, example, engine_example):
    expected = engine_example("count.output.json")
    engine = FakeVectorEngine(count=expected)
    with connected(tmp_path, engine) as (client, headers):
        body = example("count.request.json")
        response = client.post("/v1/count", json=body, headers=headers)
        assert response.status_code == 200 and response.json() == example("count.response.json") == expected
        assert engine.calls[-1] == ("count", body["filters"])
        # what the DB cannot use is OctantVector's to name (ignoredFilters), not refused here
        filters = {"player.known": "exclude", "db.mapper": "not an object", "db.future": {"x": [True]}}
        assert client.post("/v1/count", json={"filters": filters}, headers=headers).status_code == 200
        assert engine.calls[-1] == ("count", filters)


@pytest.mark.parametrize("body", [{}, {"filters": None}, {"filters": []}, {"filters": "db.mapper"}])
def test_count_invalid_shape(tmp_path, body):
    engine = FakeVectorEngine()
    with connected(tmp_path, engine) as (client, headers):
        assert client.post("/v1/count", json=body, headers=headers).status_code == 400
        assert not any(call[0] == "count" for call in engine.calls)


@pytest.mark.parametrize("route,body", [("/v1/charts", {"hashes": ["a" * 40]}), ("/v1/count", {"filters": {}})])
@pytest.mark.parametrize("failure,status,code", [
    (RequestError("private"), 400, "invalid_request"),
    (DBError("private"), 503, "not_ready"),
    (RuntimeError("private"), 500, "internal_error"),
])
def test_failures_and_recovery(tmp_path, route, body, failure, status, code):
    class Engine(FakeVectorEngine):
        def charts(self, *args):
            if self.failure:
                raise self.failure
            return super().charts(*args)

        def count(self, *args):
            if self.failure:
                raise self.failure
            return super().count(*args)
    engine = Engine()
    engine.failure = failure
    with connected(tmp_path, engine) as (client, headers):
        response = client.post(route, json=body, headers=headers)
        assert response.status_code == status and response.json()["error"]["code"] == code
        assert "private" not in response.text
        engine.failure = None
        assert client.post(route, json=body, headers=headers).status_code == 200


@pytest.mark.parametrize("route,body", [("/v1/charts", {"hashes": ["a" * 40]}), ("/v1/count", {"filters": {}})])
def test_not_ready(tmp_path, route, body):
    with connected(tmp_path, FakeVectorEngine(error=EngineUnavailableError())) as (client, headers):
        response = client.post(route, json=body, headers=headers)
        assert response.status_code == 503 and response.json()["error"]["code"] == "not_ready"

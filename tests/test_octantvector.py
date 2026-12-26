import importlib.util
import os
import sys
import warnings
from pathlib import Path
from types import ModuleType

import pytest

from octantcompass.engine import (DBError, EngineState, RequestError, SeedNotEmbeddedError, SeedNotInDBError,
                               SignatureWarning, UnknownPresetError, VectorEngine, VersionError)
from octantcompass.engine.octantvector import SUPPORTED_API, OctantVectorEngine
from octantcompass.engine.fake import FakeVectorEngine
from test_presets import assert_presets_shape
from test_recommendations import connected


@pytest.fixture
def runtime(monkeypatch, engine_example, example, tmp_path):
    """Contract-only module substitute; no OctantVector implementation is read. It lives in this process only, so
    apply_update and import_archive run here too (child_runtime: test_updates_run_in_a_child_process)."""
    monkeypatch.setattr(OctantVectorEngine, "child_runtime", None)
    (tmp_path / "db").mkdir()
    package = ModuleType("octantvector")
    module = ModuleType("octantvector.runtime")
    module.API_VERSION = "3.2"
    module.DBError = type("DBError", (Exception,), {})
    module.VersionError = type("VersionError", (module.DBError,), {})
    module.RequestError = type("RequestError", (Exception,), {})
    module.SeedNotInDBError = type("SeedNotInDBError", (module.RequestError,), {})
    module.SeedNotEmbeddedError = type("SeedNotEmbeddedError", (module.SeedNotInDBError,), {})
    module.UnknownPresetError = type("UnknownPresetError", (module.RequestError,), {})
    module.SignatureWarning = type("SignatureWarning", (UserWarning,), {})
    module.calls = []
    info = engine_example("info.json")
    info["dbVersion"] = "synthetic"

    class Handle:
        def info(self):
            module.calls.append(("info",))
            return info

    module.handle = Handle()
    module.recommendation = engine_example("recommend.output.json")
    module.recommendation["dbVersion"] = "synthetic"
    module.profile = engine_example("describe.output.json")
    module.profile["dbVersion"] = "synthetic"
    # presets(db) has the shape of contract 3 (OctantPath to OctantCompass) PresetsResponse (contract 1 (OctantCompass to OctantVector)).
    module.listing = example("presets.response.json")
    module.chart_values = engine_example("charts.output.json")
    module.counted = engine_example("count.output.json")
    module.expansion = {"count": 2, "genre": "jpop", "narrow": {"clap_htsat_unfused": 1}, "weights": {"chart_patterns": 1},
                        "difficulty": "normal"}

    def open_db(path):
        module.calls.append(("open_db", path))
        return module.handle

    def recommend(db, history, request, params):
        module.calls.append(("recommend", db, history, request, params))
        return module.recommendation

    def describe(db, history, params):
        module.calls.append(("describe", db, history, params))
        return module.profile

    def presets(db):
        module.calls.append(("presets", db))
        return module.listing

    def read_presets(path):
        module.calls.append(("read_presets", path))
        return module.listing

    def expand_preset(db, request):
        module.calls.append(("expand_preset", db, request))
        if "preset" not in request:
            return request
        if request["preset"] not in {preset["id"] for preset in module.listing["presets"]}:
            raise module.UnknownPresetError("synthetic unknown preset")
        return module.expansion

    def charts(db, hashes):
        module.calls.append(("charts", db, hashes))
        return module.chart_values

    def count(db, filters):
        module.calls.append(("count", db, filters))
        return module.counted

    def plan_update(index, local_version):
        module.calls.append(("plan_update", index, local_version))
        return index["files"]

    def apply_update(files, base, out, trust=None):
        module.calls.append(("apply_update", files, base, out, trust))
        return out

    def import_archive(path, out, trust=None):
        module.calls.append(("import_archive", path, out, trust))
        return out

    module.open_db, module.recommend, module.describe = open_db, recommend, describe
    module.presets, module.read_presets, module.expand_preset = presets, read_presets, expand_preset
    module.plan_update, module.apply_update, module.import_archive = plan_update, apply_update, import_archive
    module.charts, module.count = charts, count
    package.runtime = module
    monkeypatch.setitem(sys.modules, "octantvector", package)
    monkeypatch.setitem(sys.modules, "octantvector.runtime", module)
    return package, module


@pytest.fixture(params=["fake", "adapter", "installed"])
def contract_engine(request, tmp_path, engine_example):
    if request.param == "fake":
        info = engine_example("info.json")
        info["dbVersion"] = "synthetic"
        recommendations = engine_example("recommend.output.json")
        recommendations["dbVersion"] = "synthetic"
        profile = engine_example("describe.output.json")
        profile["dbVersion"] = "synthetic"
        return FakeVectorEngine(info=info, recommendations=recommendations, profile=profile), tmp_path
    if request.param == "adapter":
        request.getfixturevalue("runtime")
        return OctantVectorEngine(), tmp_path
    path = os.environ.get("OCTANTCOMPASS_TEST_DB")
    if path is None or importlib.util.find_spec("octantvector") is None:
        pytest.skip("requires installed OctantVector and OCTANTCOMPASS_TEST_DB")
    return OctantVectorEngine(), Path(path)


def test_common_contract1_shapes_and_determinism(contract_engine, example):
    engine, path = contract_engine
    assert isinstance(engine, VectorEngine)
    db = engine.open_db(path)
    info = engine.db_info(db)
    assert {"dbVersion", "schemaVersion", "builtAt", "calibrationId", "counts", "views", "skippedViews", "genres"} <= info.keys()
    assert isinstance(info["views"], dict) and isinstance(info["skippedViews"], list)
    for view in info["views"].values():
        assert {"role", "rowKind", "rows", "dim"} <= view.keys()
    history = example("signals.request.json")["events"]
    params = {"minViewWeight": 0.5, "warmupPlays": 3, "sessionGapMinutes": 30}
    request = {"count": 2, "difficulty": "normal"}
    result = engine.recommend(db, history, request, params)
    assert result == engine.recommend(db, history, request, params)
    assert result["dbVersion"] == info["dbVersion"]
    assert isinstance(result["items"], list)
    assert isinstance(result["aims"], dict) and isinstance(result["replaced"], list)
    for candidate in result["items"]:
        assert {"rank", "hash", "characteristic", "difficulty", "reason"} <= candidate.keys()
        assert "score" not in candidate
    assert isinstance(result["ignoredFilters"], list) and isinstance(result["overriddenFilters"], list)
    profile = engine.describe(db, history, params)
    assert profile["dbVersion"] == info["dbVersion"]
    assert {"likedMaps", "plays", "playStyles"} <= profile.keys()
    listing = engine.presets(db)
    assert_presets_shape(listing)
    assert listing == engine.presets(db)
    assert engine.read_presets(path) == listing  # the same hands from the DB folder, not opened
    assert engine.expand_preset(db, request) == request


@pytest.mark.parametrize("contract_engine", ["installed"], indirect=True)
def test_installed_engine_names_the_filters_it_did_not_use(contract_engine, example):
    """A filter the DB does not list is ignored and named, not refused (contract 1, Filters)."""
    engine, path = contract_engine
    db = engine.open_db(path)
    ids = {item["id"] for item in engine.presets(db)["filters"]}
    assert "player.known" in ids and "db.synthetic_unknown" not in ids
    history = example("signals.request.json")["events"]
    filters = {"player.known": "exclude", "db.synthetic_unknown": {"min": 1}}
    result = engine.recommend(db, history, {"count": 2}, {"filters": filters})
    assert result["ignoredFilters"] == ["db.synthetic_unknown"] and result["overriddenFilters"] == []


def test_adapter_passes_handles_arguments_and_results_unchanged(runtime, tmp_path, example):
    _, module = runtime
    engine = OctantVectorEngine()
    db = engine.open_db(tmp_path)
    assert db is module.handle
    history = example("signals.request.json")["events"]
    params = {"future": {"keep": [1]}, "minViewWeight": 0.5}
    request = example("recommendations.request.explicit.json")
    module.recommendation["items"].reverse()
    assert engine.recommend(db, history, request, params) is module.recommendation
    assert module.calls[-1] == ("recommend", db, history, request, params)
    assert module.calls[-1][2] is history and module.calls[-1][4] is params
    assert engine.describe(db, history, params) is module.profile
    assert module.calls[-1] == ("describe", db, history, params)
    assert engine.presets(db) is module.listing
    assert module.calls[-1] == ("presets", db)
    assert engine.read_presets(tmp_path) is module.listing
    assert module.calls[-1] == ("read_presets", tmp_path)
    preset_request = {**example("recommendations.request.preset.json"), "future": {"keep": True}}
    assert engine.expand_preset(db, preset_request) is module.expansion
    assert module.calls[-1] == ("expand_preset", db, preset_request) and module.calls[-1][2] is preset_request
    assert engine.expand_preset(db, request) is request
    hashes = ["1" * 40]
    assert engine.charts(db, hashes) is module.chart_values
    assert module.calls[-1] == ("charts", db, hashes) and module.calls[-1][2] is hashes
    filters = {"db.mapper": {"only": ["beatsaver:1001"]}, "future": [1]}
    assert engine.count(db, filters) is module.counted
    assert module.calls[-1] == ("count", db, filters) and module.calls[-1][2] is filters
    files = [{"opaque": "file"}]
    index = {"files": files}
    assert engine.plan_update(index, "old") is files
    assert module.calls[-1] == ("plan_update", index, "old")
    out = tmp_path / "new"
    trust = {"keys": {}, "allowUnsigned": True}
    assert engine.apply_update(files, tmp_path, out, trust) is out
    assert module.calls[-1] == ("apply_update", files, tmp_path, out, trust)
    assert engine.import_archive(tmp_path / "v.full.tar", out, trust) is out
    assert module.calls[-1] == ("import_archive", tmp_path / "v.full.tar", out, trust)


def test_signature_warnings_are_translated_and_others_pass(runtime, tmp_path):
    _, module = runtime
    other = type("OtherWarning", (UserWarning,), {})

    def apply_update(files, base, out, trust=None):
        warnings.warn(module.SignatureWarning("v2: synthetic: no manifest.sig"))
        warnings.warn(other("synthetic other warning"))
        return out
    module.apply_update = apply_update
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert OctantVectorEngine().apply_update([], None, tmp_path / "new") == tmp_path / "new"
    assert sorted((w.category.__name__, str(w.message)) for w in caught) == [
        ("OtherWarning", "synthetic other warning"), ("SignatureWarning", "v2: synthetic: no manifest.sig")]
    assert next(w for w in caught if w.category.__name__ == "SignatureWarning").category is SignatureWarning

    def import_archive(path, out, trust=None):
        warnings.warn(module.SignatureWarning("v3: synthetic: no manifest.sig"))
        return out
    module.import_archive = import_archive
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert OctantVectorEngine().import_archive(tmp_path / "v3.full.tar", tmp_path / "v3") == tmp_path / "v3"
    assert [(w.category, str(w.message)) for w in caught] == [(SignatureWarning, "v3: synthetic: no manifest.sig")]


@pytest.mark.parametrize("version", ["1.2", "1.10", "2.0", "2.2", "3.0", "3.1", "4.0", "3", "3.x", "garbage", None, "missing"])
def test_incompatible_api_version_never_opens_db(runtime, monkeypatch, tmp_path, version):
    package, module = runtime
    if version == "missing":
        del module.API_VERSION
    else:
        module.API_VERSION = version
    state = EngineState(OctantVectorEngine())
    state.load(tmp_path)
    assert state.snapshot.status == "degraded" and state.snapshot.reason == "engine_incompatible"
    assert module.calls == []


def test_a_state_that_does_not_hold_checks_the_db_and_keeps_only_its_info(runtime, tmp_path):
    """dbupdate.LocalDatabase (the window, the `db` commands) checks a new DB as the host will open it, and keeps
    no DB in its own process."""
    state = EngineState(OctantVectorEngine(), hold=False)
    prepared = state.prepare(tmp_path / "db")
    held = EngineState(OctantVectorEngine()).prepare(tmp_path / "db")
    assert prepared.db is None and held.db is not None
    assert prepared.status == "ready" and prepared.info == held.info


@pytest.mark.parametrize("version", ["3.2", "3.10"])
def test_compatible_api_version_is_ready(runtime, tmp_path, version):
    _, module = runtime
    module.API_VERSION = version
    state = EngineState(OctantVectorEngine())
    state.load(tmp_path)
    assert state.snapshot.status == "ready"


@pytest.mark.parametrize("upstream,local,method", [("DBError", DBError, "open_db"), ("VersionError", VersionError, "open_db"),
    ("RequestError", RequestError, "recommend"), ("SeedNotInDBError", SeedNotInDBError, "recommend"),
    ("SeedNotEmbeddedError", SeedNotEmbeddedError, "recommend"), ("UnknownPresetError", UnknownPresetError, "expand_preset"),
    ("RequestError", RequestError, "expand_preset"),
    ("VersionError", VersionError, "plan_update"), ("DBError", DBError, "apply_update")])
def test_error_types_are_translated(runtime, tmp_path, upstream, local, method):
    _, module = runtime
    failure = getattr(module, upstream)("synthetic error")
    def fail(*args):
        raise failure
    setattr(module, method, fail)
    args = {"open_db": [tmp_path], "recommend": [module.handle, [], {}, {}], "expand_preset": [module.handle, {"preset": "all"}],
            "plan_update": [{}, None], "apply_update": [[], None, tmp_path]}[method]
    with pytest.raises(local) as caught:
        getattr(OctantVectorEngine(), method)(*args)
    assert type(caught.value) is local and caught.value.__cause__ is failure


@pytest.mark.parametrize("upstream,reason", [("VersionError", "schema_unsupported"), ("DBError", "db_invalid"), ("missing", "db_missing")])
def test_adapter_db_failures_reach_health_and_preserve_signals(runtime, tmp_path, upstream, reason):
    _, module = runtime
    def fail(path):
        raise FileNotFoundError() if upstream == "missing" else getattr(module, upstream)("private")
    module.open_db = fail
    with connected(tmp_path, OctantVectorEngine()) as (client, headers):
        health = client.get("/v1/health").json()
        assert health["status"] == "degraded" and health["reason"] == reason
        assert client.post("/v1/recommendations", json={"count": 2}, headers=headers).status_code == 503
        assert client.get("/v1/presets", headers=headers).json()["error"]["code"] == "not_ready"
        assert client.post("/v1/signals", json={"events": [{"type": "like", "hash": "a" * 40, "at": "2026-10-04T00:00:00Z"}]}, headers=headers).json()["count"] == 1


def test_missing_engine_is_degraded(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "octantvector", None)
    state = EngineState(OctantVectorEngine())
    state.load(tmp_path)
    assert state.snapshot.status == "degraded" and state.snapshot.reason == "engine_unavailable"


@pytest.mark.parametrize("upstream,status,code", [("RequestError", 400, "invalid_request"), ("SeedNotInDBError", 404, "seed_not_found"),
    ("SeedNotEmbeddedError", 404, "seed_not_embedded"), ("unexpected", 500, "internal_error")])
def test_runtime_recommendation_errors_reach_http(runtime, tmp_path, upstream, status, code):
    _, module = runtime
    failure = RuntimeError("private") if upstream == "unexpected" else getattr(module, upstream)("private")
    def fail(*args):
        raise failure
    module.recommend = fail
    with connected(tmp_path, OctantVectorEngine()) as (client, headers):
        response = client.post("/v1/recommendations", json={"count": 1}, headers=headers)
        assert response.status_code == status and response.json()["error"]["code"] == code
        if code != "seed_not_embedded":  # that message names the seed on purpose (api)
            assert "private" not in response.text


def test_version_check_precedes_missing_db(runtime, tmp_path):
    package, module = runtime
    path = tmp_path / "missing"
    module.API_VERSION = "2.2"
    state = EngineState(OctantVectorEngine())
    state.load(path)
    assert state.snapshot.reason == "engine_incompatible"
    module.API_VERSION = "3.2"
    state = EngineState(OctantVectorEngine())
    state.load(path)
    assert state.snapshot.reason == "db_missing"
    assert module.calls == []


def test_adapter_http_roundtrip_preserves_history_params_and_candidates(runtime, tmp_path, example):
    _, module = runtime
    events = example("signals.request.json")["events"]
    params = {"minViewWeight": 0.5, "sessionGapMinutes": 40, "warmupPlays": 4, "future": [1, 2]}
    module.recommendation["items"].reverse()
    with connected(tmp_path, OctantVectorEngine()) as (client, headers):
        assert client.post("/v1/signals", json={"events": events}, headers=headers).status_code == 200
        response = client.post("/v1/recommendations", json={"count": 1, "difficulty": "auto", "params": params}, headers=headers)
        assert response.status_code == 200
        assert response.json()["candidates"] == module.recommendation["items"]
        # the measured NPS reaches the client as OctantVector gave it, null included (OctantPath and Android show it)
        assert [c["nps"] for c in response.json()["candidates"]] == [None, 4.83]
        assert module.calls[-1] == ("recommend", module.handle, events, {"count": 1, "difficulty": "warmup"}, params)


def test_adapter_http_relays_presets_and_expanded_requests(runtime, tmp_path, example):
    _, module = runtime
    request = example("recommendations.request.preset.json")
    module.expansion = {"count": 30, "genre": "jpop", "narrow": {"clap_htsat_unfused": 1}, "params": request["params"]}
    with connected(tmp_path, OctantVectorEngine()) as (client, headers):
        assert client.get("/v1/presets", headers=headers).json() == module.listing
        assert client.get("/v1/health", headers=headers).json()["presetsRevision"] == module.listing["revision"]
        response = client.post("/v1/recommendations", json=request, headers=headers)
        assert response.status_code == 200
        assert module.calls[-2:] == [("expand_preset", module.handle, request),
                                     ("recommend", module.handle, [], {"count": 30, "genre": "jpop", "narrow": {"clap_htsat_unfused": 1}}, request["params"])]
        response = client.post("/v1/recommendations", json={**request, "preset": "pumpup"}, headers=headers)
        assert response.status_code == 400 and response.json() == example("error.unknown_preset.json")


def test_supported_api_and_a_fixed_octantvector():
    import re
    import tomllib
    assert SUPPORTED_API == (3, 2)
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    source = project["tool"]["uv"]["sources"]["octantvector"]
    assert source["git"] == "https://github.com/BeatOctant/OctantVector.git"
    # A release tag, or one commit between releases (2026-10-19: a release only once several changes gather);
    # never a branch, which would move under the lock.
    assert set(source) in ({"git", "tag"}, {"git", "rev"})
    assert re.fullmatch(r"v\d+\.\d+\.\d+", source["tag"]) if "tag" in source else re.fullmatch(r"[0-9a-f]{40}", source["rev"])


def test_cli_serves_octantvector_by_default_and_not_imported_for_pairing(tmp_path, monkeypatch):
    from octantcompass.cli import main
    import octantcompass.cli as cli
    monkeypatch.setitem(sys.modules, "octantvector", None)
    assert main(["env", "list", "--data-dir", str(tmp_path)]) == 0
    selected = []
    async def serve(config, factory, **_):
        app = factory()
        selected.append(app.state.engine.engine)
        return 0
    monkeypatch.setattr(cli, "serve", serve)
    assert main(["serve", "--data-dir", str(tmp_path)]) == 0
    assert isinstance(selected[-1], OctantVectorEngine)
    assert main(["serve", "--data-dir", str(tmp_path), "--fake-engine"]) == 0
    assert isinstance(selected[-1], FakeVectorEngine)


def test_updates_run_in_a_child_process(runtime, monkeypatch, tmp_path):
    """apply_update and import_archive run in a spawned child (child_runtime), so the memory of building the new DB
    goes back with it; its result, its signature warnings and its errors come back as in this process."""
    import os
    monkeypatch.setattr(OctantVectorEngine, "child_runtime", "child_runtime_example")
    engine = OctantVectorEngine()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out = engine.apply_update([], None, tmp_path / "new", None)
    assert out == tmp_path / "new" and (tmp_path / "new" / "pid").read_text() != str(os.getpid())
    assert [str(w.message) for w in caught if w.category is SignatureWarning] == ["new: synthetic: no manifest.sig"]
    with pytest.raises(VersionError, match="schemaVersion"):
        engine.import_archive(tmp_path / "newer.full.tar", tmp_path / "x", None)
    with pytest.raises(DBError, match="broken") as raised:
        engine.import_archive(tmp_path / "broken.full.tar", tmp_path / "x", None)
    assert not isinstance(raised.value, VersionError)
    (tmp_path / "v9").mkdir()
    info = engine.check_db(tmp_path / "v9")  # opened in the child: only what the DB says comes back
    assert info["dbVersion"] == "v9" and info["pid"] != os.getpid()
    (tmp_path / "newer").mkdir()
    with pytest.raises(VersionError, match="schemaVersion"):
        engine.check_db(tmp_path / "newer")
    with pytest.raises(FileNotFoundError):
        engine.check_db(tmp_path / "none")


def test_a_child_of_the_executable_imports_from_its_own_files(monkeypatch):
    """A spawned child is handed its parent's sys.path; a child of the window unpacked itself elsewhere, so it puts the
    path it started with back before importing OctantVector."""
    from octantcompass import frozen
    monkeypatch.setattr(frozen, "STARTUP_PATH", ("/child/base_library.zip", "/child"))
    monkeypatch.setattr(sys, "path", ["/parent/base_library.zip", "/parent", "/child"])
    frozen.restore_import_path()
    assert sys.path == ["/parent/base_library.zip", "/parent", "/child"]  # not the executable: nothing changes
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    frozen.restore_import_path()
    assert sys.path == ["/child/base_library.zip", "/child"]

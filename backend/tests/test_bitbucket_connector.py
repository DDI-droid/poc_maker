"""DPA connector = DPA's Bitbucket workspace, limited to an allowlist of repos (all branches). Runs against a fake
Bitbucket Cloud API that also hosts a repo outside the allowlist."""

import base64

import httpx
import pytest

from pocmaker import config, connectors, sandbox
from pocmaker.connectors import BitbucketConnector, BitbucketError, DummyDPAConnector, NotVisible
from pocmaker.research import research_tools

H_MASTER, H_FEATURE, S_MAIN = "a" * 40, "b" * 40, "c" * 40

REPOS = {
    "healthcare_poc": {
        "meta": {"name": "healthcare_poc", "description": "", "language": "python", "mainbranch": {"name": "master"},
                 "updated_on": "2026-09-02T10:00:00Z", "links": {"html": {"href": "https://bitbucket.org/dpa/healthcare_poc"}}},
        "branches": [{"name": "master", "target": {"hash": H_MASTER, "date": "2026-01-10T00:00:00Z", "message": "init"}},
                     {"name": "feature/deployment-setup",
                      "target": {"hash": H_FEATURE, "date": "2026-09-02T00:00:00Z", "message": "Security headers\nmore"}}],
        "trees": {H_MASTER: {"": [(".gitignore", "commit_file")]},
                  H_FEATURE: {"": [("README.md", "commit_file"), ("client", "commit_directory"), ("server", "commit_directory")],
                              "client": [("client/app.js", "commit_file")]}},
        "files": {(H_FEATURE, "README.md"): "# ReadmitIQ\nHospital readmission risk prediction with a FastAPI model API.",
                  (H_FEATURE, "client/app.js"): "console.log('patient pulse')"},
    },
    "social_listening": {
        "meta": {"name": "social_listening", "description": "Brand mentions and sentiment dashboard", "language": "python",
                 "mainbranch": {"name": "main"}, "links": {"html": {"href": "https://bitbucket.org/dpa/social_listening"}}},
        "branches": [{"name": "main", "target": {"hash": S_MAIN, "date": "2026-10-01T00:00:00Z", "message": "dashboards"}}],
        "trees": {S_MAIN: {"": [("README.md", "commit_file"), ("src", "commit_directory")]}},
        "files": {(S_MAIN, "README.md"): "# Social listening\nTwitter and news sentiment tracking for brands."},
    },
    "secret_repo": {"meta": {"name": "secret_repo", "description": "must never be seen"}, "branches": [], "trees": {}, "files": {}},
}


def fake_bitbucket():
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        parts = req.url.path.split("/")  # ['', '2.0', 'repositories', ws, slug, ...]
        if parts[:3] != ["", "2.0", "repositories"] or parts[3] != "dpa" or parts[4] not in REPOS:
            return httpx.Response(404, json={"error": "not found"})
        repo, rest = REPOS[parts[4]], parts[5:]
        if not rest:
            return httpx.Response(200, json=repo["meta"])
        if rest[:2] == ["refs", "branches"]:
            return httpx.Response(200, json={"values": repo["branches"], "pagelen": 100})
        if rest[0] == "src":
            commit, path = rest[1], "/".join(rest[2:]).rstrip("/")
            if req.url.path.endswith("/") or path in repo["trees"].get(commit, {}):
                tree = repo["trees"].get(commit, {}).get(path)
                if tree is None:
                    return httpx.Response(404, json={})
                return httpx.Response(200, json={"pagelen": 100, "values": [{"path": p, "type": t} for p, t in tree]})
            if (commit, path) in repo["files"]:
                return httpx.Response(200, text=repo["files"][(commit, path)], headers={"content-type": "text/plain"})
        return httpx.Response(404, json={})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


def _conn():
    client, seen = fake_bitbucket()
    return BitbucketConnector("dpa", ["healthcare_poc", "social_listening"], {"Authorization": "Bearer t0k"}, client), seen


async def test_only_allowlisted_repos_are_visible_and_never_requested():
    c, seen = _conn()
    for repo in ("secret_repo", "dpa/secret_repo", "https://bitbucket.org/dpa/secret_repo", "otherws/healthcare_poc"):
        with pytest.raises(NotVisible):
            await c.details(repo)
        with pytest.raises(NotVisible):
            await c.read_file(repo, "README.md")
    assert not any("secret_repo" in str(r.url) or "otherws" in str(r.url) for r in seen)  # refused before any request
    tools = {t.name: t for t in research_tools([c])}
    out = await tools["dpa_read"].fn({"repo": "secret_repo", "path": "README.md"})
    assert out.startswith("error:") and "not visible" in out  # the agent is told, the round doesn't fail


async def test_empty_main_branch_defaults_to_the_newest_branch_with_code():
    c, seen = _conn()
    d = await c.details("healthcare_poc")
    assert d["branch"] == "feature/deployment-setup" and "client/" in d["files"]
    assert "readmission" in d["readme"] and [b["name"] for b in d["branches"]] == ["feature/deployment-setup", "master"]
    assert d["branches"][0]["message"] == "Security headers"
    src = [str(r.url) for r in seen if "/src/" in str(r.url)]
    assert src and not any("feature/deployment-setup" in u for u in src)  # branch names resolved to commit hashes


async def test_any_branch_can_be_listed_and_read_by_name():
    c, _ = _conn()
    listing = await c.list_dir("healthcare_poc", "client", branch="feature/deployment-setup")
    assert listing["entries"] == [{"path": "client/app.js", "type": "file"}]
    f = await c.read_file("dpa/healthcare_poc", "client/app.js", branch="feature/deployment-setup")
    assert f["content"] == "console.log('patient pulse')" and f["branch"] == "feature/deployment-setup"
    master = await c.list_dir("healthcare_poc", "", branch="master")
    assert [e["path"] for e in master["entries"]] == [".gitignore"]
    with pytest.raises(BitbucketError, match="no branch 'dev'.*feature/deployment-setup"):
        await c.read_file("healthcare_poc", "README.md", branch="dev")


async def test_paths_cannot_leave_the_repo():
    c, seen = _conn()
    with pytest.raises(NotVisible):
        await c.read_file("healthcare_poc", "../secret_repo/README.md")
    with pytest.raises(NotVisible):
        await c.list_dir("healthcare_poc", "client/../../secret_repo")
    assert not any("secret_repo" in str(r.url) for r in seen)


async def test_search_finds_repos_by_readme_and_description():
    c, _ = _conn()
    hits = await c.search("hospital readmission risk")
    assert [a.name for a in hits] == ["healthcare_poc"]
    assert hits[0].kind == "repo" and hits[0].url == "https://bitbucket.org/dpa/healthcare_poc"
    assert hits[0].description.startswith("ReadmitIQ")  # no repo description: first README line
    assert [a.name for a in await c.search("brand sentiment dashboard")] == ["social_listening"]
    assert await c.search("invoice approval") == []


async def test_requests_carry_the_token_but_nothing_returned_does():
    c, seen = _conn()
    d = await c.details("social_listening")
    assert all(r.headers["authorization"] == "Bearer t0k" for r in seen)
    assert "t0k" not in str(d) and "t0k" not in str(c.describe())


def test_credentials_come_from_the_environment_and_never_reach_agent_commands(monkeypatch):
    for k in ("BITBUCKET_ACCESS_TOKEN", "BITBUCKET_EMAIL", "BITBUCKET_API_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    assert BitbucketConnector.auth_from_env() is None
    monkeypatch.setenv("BITBUCKET_API_TOKEN", "api-tok")
    assert BitbucketConnector.auth_from_env() == {"Authorization": "Bearer api-tok"}  # no email needed
    monkeypatch.setenv("BITBUCKET_EMAIL", "me@example.com")
    expected = "Basic " + base64.b64encode(b"me@example.com:api-tok").decode()
    assert BitbucketConnector.auth_from_env() == {"Authorization": expected}
    monkeypatch.setenv("BITBUCKET_ACCESS_TOKEN", "repo-tok")
    assert BitbucketConnector.auth_from_env() == {"Authorization": "Bearer repo-tok"}
    env = sandbox.clean_env()
    assert not any(k.startswith("BITBUCKET") for k in env)


def test_connector_choice(monkeypatch):
    base = config.get_settings()
    for k in ("BITBUCKET_ACCESS_TOKEN", "BITBUCKET_EMAIL", "BITBUCKET_API_TOKEN"):
        monkeypatch.delenv(k, raising=False)

    def use(**kw):
        s = base.model_copy(update=kw)
        monkeypatch.setattr(config, "get_settings", lambda: s)

    use(bitbucket_workspace=None)
    [dummy] = connectors.get_connectors()
    assert isinstance(dummy, DummyDPAConnector)
    assert [t.name for t in research_tools([dummy])].count("dpa_repo") == 0
    use(bitbucket_workspace="dpa")
    assert connectors.get_connectors() == []  # configured but no credentials: no invented "internal" assets
    monkeypatch.setenv("BITBUCKET_ACCESS_TOKEN", "repo-tok")
    use(bitbucket_workspace="dpa", bitbucket_repos="healthcare_poc, Social_Listening")
    [bb] = connectors.get_connectors()
    assert isinstance(bb, BitbucketConnector) and bb.repos == ["healthcare_poc", "social_listening"]
    assert {"dpa_repo", "dpa_list", "dpa_read"} <= {t.name for t in research_tools([bb])}

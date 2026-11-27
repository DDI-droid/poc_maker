"""DPA code reuse: the survey's picked DPA files reach the build (vendor/dpa, read-only) and the plan adapts them,
instead of the plan agent treating DPA code as "unavailable" and re-inventing it."""

import inspect

import pytest

from pocmaker import dpa_reuse
from pocmaker.connectors import BitbucketConnector, Connector, NotVisible
from pocmaker.domain import AgentRun, Stage

from pocmaker.orchestrator import Orchestrator
from pocmaker.stages import develop, plan, survey
from pocmaker.store import EventBus, ProjectStore
from pocmaker.workspace import Workspace
from tests.test_bitbucket_connector import S_MAIN, REPOS, fake_bitbucket
from tests.test_core import FakeLLM

SENTIMENT = "def score(text):\n    return 0.0\n"


class FakeDPA(Connector):
    """Two allowlisted repos; anything else is refused the way BitbucketConnector refuses it."""
    name = "fake-dpa"

    def __init__(self, files=None, truncated=()):
        self.files = files or {}
        self.truncated = set(truncated)
        self.calls = []

    async def search(self, query, limit=8):
        return []

    async def get(self, asset_id):
        return None

    async def read_file(self, repo, path, branch=None):
        self.calls.append((repo, path, branch))
        if repo not in ("social_listening", "healthcare_portal"):
            raise NotVisible(f"'{repo}' is not visible")
        if (repo, path) not in self.files:
            raise FileNotFoundError(path)
        return {"repo": repo, "branch": branch or "main", "path": path, "truncated": (repo, path) in self.truncated,
                "content": self.files[(repo, path)]}


@pytest.fixture
def setup(tmp_path):
    store = ProjectStore(tmp_path)
    orch = Orchestrator(store, EventBus(), FakeLLM())
    p = store.create("CuisineScope")
    ws = Workspace(store.workspace(p.id))
    return orch, p, ws


def picks(*paths, repo="social_listening", branch="competitive-insights-pipeline"):
    return [{"repo": repo, "branch": branch, "path": x} for x in paths]


# ---------- survey: which files ----------

def test_the_survey_names_the_files_to_reuse():
    s = {"dpa_assets": [{"name": "social_listening", "repo": "social_listening", "branch": "competitive-insights-pipeline",
                         "paths": ["minimal_insights/sentiment_analyzer.py", "/minimal_insights/trend_analysis.py",
                                   "minimal_insights/sentiment_analyzer.py", "../etc/passwd", "data/model.bin",
                                   "kg_service/README.md"]}]}
    got = dpa_reuse.pick_files(s)
    assert [f["path"] for f in got] == ["minimal_insights/sentiment_analyzer.py", "minimal_insights/trend_analysis.py",
                                        "kg_service/README.md"]
    assert {f["repo"] for f in got} == {"social_listening"} and got[0]["branch"] == "competitive-insights-pipeline"


def test_without_named_paths_it_uses_what_the_survey_agents_read():
    run = AgentRun(name="survey:research", role="researcher", stage=Stage.SURVEY, round=1, task="t")
    run.trail = [
        '2: dpa_repo {"repo": "social_listening", "branch": "competitive-insights-pipeline"} -> {"id": "bitbucket:x"}',
        '4: dpa_read {"repo": "social_listening", "branch": "competitive-insights-pipeline", "path": "minimal_insights/sentiment_analyzer.py"} -> {"repo": "social_listening"',
        '4: dpa_read {"repo": "minimal_insights/frontend", "path": "README.md"} -> error: \'minimal_insights/frontend\' is not visible',
        '5: dpa_read {"path": "kg_service/pipeline.py", "repo": "social_listening"} -> {"repo": "social_listening"',
    ]
    other = AgentRun(name="dev:t1", role="coder", stage=Stage.DEVELOP, round=1, task="t")
    other.trail = ['1: dpa_read {"repo": "social_listening", "path": "secret.py"} -> {"repo": "social_listening"']
    got = dpa_reuse.pick_files({"dpa_assets": [{"name": "social_listening", "use_for": "sentiment"}]}, [run, other])
    assert [(f["repo"], f["path"]) for f in got] == [("social_listening", "minimal_insights/sentiment_analyzer.py"),
                                                     ("social_listening", "kg_service/pipeline.py")]
    # The survey picked no DPA asset: nothing is copied, whatever the agents glanced at.
    assert dpa_reuse.pick_files({"dpa_assets": []}, [run]) == []


def test_at_most_twelve_files():
    s = {"dpa_assets": [{"repo": "social_listening", "paths": [f"m/f{i}.py" for i in range(30)]}]}
    assert len(dpa_reuse.pick_files(s)) == dpa_reuse.MAX_FILES == 12


def test_the_survey_asks_for_paths_and_records_the_pick():
    assert '"paths"' in survey.SYNTH and "cleared for reuse" in survey.SYNTH
    src = inspect.getsource(survey.run)
    assert 'survey["dpa_files"] = dpa_reuse.pick_files(survey, p.runs)' in src
    assert "dpa_reuse.agent_reads(p.runs)" in src  # the synthesis sees which files the agents actually read


# ---------- plan: told the files will be there ----------

def test_the_plan_is_told_the_dpa_files_are_in_the_workspace(setup):
    orch, p, ws = setup
    p.survey = {"strategy": "compose", "dpa_files": picks("minimal_insights/sentiment_analyzer.py")}
    files = plan.dpa_files(p)
    task = plan.plan_task(orch, p, files)
    assert "vendor/dpa/social_listening/minimal_insights/sentiment_analyzer.py" in task
    assert "ARE available" in task and "at least one task that adapts them" in task and "credit" in task
    assert '"dpa_files"' not in task.split("## DPA code")[0]  # not repeated inside the survey JSON
    assert plan.plan_task(orch, p, []).count("## DPA code") == 0


def test_no_task_owns_the_read_only_copies():
    out = plan.normalise({"tasks": [{"id": "t1", "files": ["app/sentiment.py", "vendor/dpa/social_listening/x.py"]}]})
    assert "app/sentiment.py" in out["tasks"][0]["files"]
    assert not any(f.startswith("vendor/") for f in out["tasks"][0]["files"])


# ---------- develop: copied once, read-only ----------

async def test_the_build_gets_the_files_and_says_so(setup):
    orch, p, ws = setup
    dpa = FakeDPA({("social_listening", "minimal_insights/sentiment_analyzer.py"): SENTIMENT,
                   ("social_listening", "minimal_insights/trend_analysis.py"): "def trend():\n    pass\n"})
    orch.connectors = [dpa]
    p.plan = {"tasks": [], "dpa_files": picks("minimal_insights/sentiment_analyzer.py", "minimal_insights/trend_analysis.py")}
    note = await dpa_reuse.fetch(orch, p, ws)
    assert note == ("Copied 2 files from DPA's social_listening (competitive-insights-pipeline) into vendor/dpa "
                    "for reuse.")
    got = ws.root / "vendor/dpa/social_listening/minimal_insights/sentiment_analyzer.py"
    assert got.read_text(encoding="utf-8") == SENTIMENT
    assert "social_listening/minimal_insights/trend_analysis.py" in (ws.root / "vendor/dpa/README.md").read_text(encoding="utf-8")
    # Read-only for every agent: they adapt it into app/.
    assert ws.write("vendor/dpa/social_listening/minimal_insights/sentiment_analyzer.py", "x", "t1").startswith("error")
    assert ws.write("app/sentiment.py", "x", "t1").startswith("wrote")
    # The next build (a change request, a repair) doesn't fetch or announce them again.
    dpa.calls.clear()
    assert await dpa_reuse.fetch(orch, p, ws) is None and dpa.calls == []


async def test_other_repos_and_unusable_files_are_never_copied(setup):
    orch, p, ws = setup
    big = "x" * (dpa_reuse.MAX_TOTAL_CHARS - 10)
    dpa = FakeDPA({("social_listening", "a.py"): big, ("social_listening", "b.py"): "y" * 100,
                   ("social_listening", "cut.py"): "partial"}, truncated={("social_listening", "cut.py")})
    orch.connectors = [dpa]
    p.plan = {"dpa_files": picks("a.py", "b.py", "cut.py") + picks("x.py", repo="secret_repo")}
    note = await dpa_reuse.fetch(orch, p, ws)
    assert note == ("Copied 1 file from DPA's social_listening (competitive-insights-pipeline) into vendor/dpa for "
                    "reuse. 3 could not be copied.")
    assert (ws.root / "vendor/dpa/social_listening/a.py").exists()
    assert not (ws.root / "vendor/dpa/social_listening/b.py").exists()  # over the 200k total
    assert not (ws.root / "vendor/dpa/social_listening/cut.py").exists()  # cut off at the connector's limit
    assert not (ws.root / "vendor/dpa/secret_repo").exists()


async def test_the_real_connector_allowlist_applies(setup, monkeypatch):
    orch, p, ws = setup
    client, seen = fake_bitbucket()
    monkeypatch.setitem(REPOS["social_listening"]["files"], (S_MAIN, "src/sentiment.py"), SENTIMENT)
    orch.connectors = [BitbucketConnector("dpa", ["social_listening"], {"Authorization": "Bearer t0k"}, client)]
    p.plan = {"dpa_files": [{"repo": "social_listening", "branch": "", "path": "src/sentiment.py"},
                            {"repo": "secret_repo", "branch": "", "path": "README.md"},
                            {"repo": "healthcare_poc", "branch": "", "path": "README.md"}]}
    note = await dpa_reuse.fetch(orch, p, ws)
    assert note == "Copied 1 file from DPA's social_listening (main) into vendor/dpa for reuse. 2 could not be copied."
    assert (ws.root / "vendor/dpa/social_listening/src/sentiment.py").read_text(encoding="utf-8") == SENTIMENT
    assert not any("/secret_repo" in str(r.url) or "/healthcare_poc" in str(r.url) for r in seen)


async def test_nothing_happens_without_picks_or_a_connector(setup):
    orch, p, ws = setup
    p.plan = {"tasks": []}
    orch.connectors = [FakeDPA({("social_listening", "a.py"): "a"})]
    assert await dpa_reuse.fetch(orch, p, ws) is None
    p.plan = {"dpa_files": picks("a.py")}
    orch.connectors = []
    assert await dpa_reuse.fetch(orch, p, ws) is None
    assert not (ws.root / "vendor").exists()


def test_the_build_fetches_them_next_to_the_users_files():
    src = inspect.getsource(develop.run)
    assert src.index("stage_user_files") < src.index("dpa_reuse.fetch") < src.index("install_contracts")

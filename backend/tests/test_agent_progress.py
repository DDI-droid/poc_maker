"""Coding agents must write their files within their step budget (box1 live run: mimo spent 12 of 14 steps reading
and trying to install packages, then ran out with 3 of 4 owned files unwritten, on every attempt), and what an
agent did must be recorded (no transcript existed to diagnose that)."""

import json
from types import SimpleNamespace as NS

from pocmaker.agents import AgentSpec, Tool, obj, run_agent
from pocmaker.domain import AgentRun, Brief, Project, Stage
from pocmaker.llm import ChatResult, ToolCall
from pocmaker.stages import develop
from pocmaker.workspace import Workspace


class ScriptedLLM:
    """Replies with the given tool calls in order and records the messages it was sent at each step."""

    def __init__(self, calls):
        self.calls, self.seen = list(calls), []

    async def chat(self, role, messages, **kw):
        self.seen.append([dict(m) for m in messages])
        name, args = self.calls.pop(0)
        return ChatResult(content="", tool_calls=[ToolCall(id=f"c{len(self.seen)}", name=name, arguments=args)])


async def test_checkpoint_nudges_the_agent_and_every_tool_call_is_on_the_trail():
    async def read(a):
        return f"contents of {a['path']}"

    llm = ScriptedLLM([("read_file", {"path": "a.md"}), ("read_file", {"path": "b.md"}),
                       ("finish", {"result": {"summary": "done"}})])
    spec = AgentSpec(name="dev:t1", role="coder", system="s", task="t", max_steps=6,
                     tools=[Tool("read_file", "read", obj({"path": {"type": "string"}}), read)],
                     checkpoint=lambda step, total: "write your files now" if step == 2 else None)
    run = AgentRun(stage=Stage.DEVELOP, round=1, name="dev:t1", role="coder", task="t")
    result = await run_agent(NS(llm=llm), Project(name="p"), spec, run)
    assert result == {"summary": "done"}
    assert not any(m["content"] == "write your files now" for m in llm.seen[0])
    assert llm.seen[1][-1] == {"role": "user", "content": "write your files now"}  # sent before the step-2 call
    assert run.trail[0].startswith('1: read_file {"path": "a.md"} -> contents of a.md')
    assert run.trail[1] == "2: (nudged)" and run.trail[2].startswith("2: read_file")


def _task_ws(tmp_path):
    ws = Workspace(tmp_path / "ws")
    task = {"id": "t1", "title": "Backend core", "files": ["app/db.py", "app/models.py", "app/parser.py", "app/rules.py"],
            "depends_on": [], "status": "todo"}
    ws.owners = develop.round_owners([task], {"t1": "todo"}, {"t1"})
    p = Project(name="p")
    p.brief = Brief(title="Invoice Tracker")
    p.plan = {"tasks": [task]}
    return p, task, ws


def test_coder_budget_grows_with_owned_files_and_the_deadline_names_missing_ones(tmp_path):
    p, task, ws = _task_ws(tmp_path)
    spec = develop.coder_spec(p, task, ws, [])
    assert spec.max_steps == 20  # 4 owned files
    assert spec.checkpoint(3, 20) is None  # first half: no nudge
    nudge = spec.checkpoint(10, 20)
    assert "app/db.py" in nudge and "app/rules.py" in nudge and "write_file" in nudge
    for f in task["files"]:
        (ws.root / f).parent.mkdir(parents=True, exist_ok=True)
        (ws.root / f).write_text("x = 1\n" * 5, encoding="utf-8")
    assert spec.checkpoint(12, 20) is None  # everything written: leave it alone


def test_retry_feedback_says_what_the_last_attempt_spent_its_steps_on():
    run = AgentRun(stage=Stage.DEVELOP, round=1, name="dev:t1", role="coder", task="t", steps=14,
                   trail=["1: read_file {} -> x", "2: run {} -> exit 1", "3: run {} -> exit 1", "8: (nudged)",
                          "13: write_file {} -> wrote app/parser.py"])
    text = develop.attempt_feedback("agent ran out of steps", run, ["app/db.py", "app/rules.py"])
    assert "14 steps" in text and "run x2" in text and "read_file x1" in text and "write_file x1" in text
    assert "(nudged)" not in text and "app/db.py, app/rules.py" in text and "first" in text


async def test_run_tool_timeout_is_seconds_and_capped(tmp_path, monkeypatch):
    ws = Workspace(tmp_path)
    seen = []

    async def fake_run(cmd, timeout=180):
        seen.append(timeout)
        return "exit 0\n"

    monkeypatch.setattr(ws, "run", fake_run)
    run_tool = next(t for t in ws.tools("t1") if t.name == "run")
    await run_tool.fn({"command": "pytest", "timeout": 120000})  # a model passing milliseconds
    await run_tool.fn({"command": "ls"})
    await run_tool.fn({"command": "ls", "timeout": "soon"})
    assert seen == [900.0, 180.0, 180.0]


async def test_repeated_identical_calls_get_a_short_answer_not_the_same_output_again():
    """box1 live test: an agent re-read contracts.json and re-listed empty folders for 16 steps (468k tokens)."""
    reads = []

    async def read(a):
        reads.append(a["path"])
        return "x" * 5000

    llm = ScriptedLLM([("read_file", {"path": "contracts.json"}), ("read_file", {"path": "contracts.json"}),
                       ("finish", {"result": {"summary": "done"}})])
    spec = AgentSpec(name="dev:t6", role="coder", system="s", task="t", max_steps=5,
                     tools=[Tool("read_file", "read", obj({"path": {"type": "string"}}), read)])
    await run_agent(NS(llm=llm), Project(name="p"), spec,
                    AgentRun(stage=Stage.DEVELOP, round=1, name="dev:t6", role="coder", task="t"))
    tool_msgs = [m for m in llm.seen[2] if m["role"] == "tool"]
    assert len(tool_msgs[0]["content"]) == 5000
    assert "same result as your identical read_file call at step 1" in tool_msgs[1]["content"]


async def test_at_most_eight_tool_calls_run_per_step_and_every_call_is_answered():
    ran = []

    async def ls(a):
        ran.append(a["path"])
        return []

    class ManyCalls(ScriptedLLM):
        async def chat(self, role, messages, **kw):
            self.seen.append([dict(m) for m in messages])
            if len(self.seen) == 1:
                return ChatResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="list_files", arguments={"path": f"d{i}"})
                                                          for i in range(12)])
            return ChatResult(content="", tool_calls=[ToolCall(id="f", name="finish", arguments={"result": {}})])

    llm = ManyCalls([])
    spec = AgentSpec(name="dev:t6", role="coder", system="s", task="t", max_steps=3,
                     tools=[Tool("list_files", "ls", obj({"path": {"type": "string"}}), ls)])
    await run_agent(NS(llm=llm), Project(name="p"), spec,
                    AgentRun(stage=Stage.DEVELOP, round=1, name="dev:t6", role="coder", task="t"))
    answers = [m for m in llm.seen[1] if m["role"] == "tool"]
    assert len(ran) == 8 and len(answers) == 12 and {m["tool_call_id"] for m in answers} == {f"c{i}" for i in range(12)}
    assert all(m["content"].startswith("skipped") for m in answers[8:])


def test_context_is_compacted_before_it_outgrows_the_budget(monkeypatch):
    from pocmaker import agents

    monkeypatch.setattr(agents, "CONTEXT_CHARS", 40_000)
    big = "y" * 3000
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]
    for i in range(12):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"w{i}", "type": "function", "function": {
            "name": "write_file", "arguments": json.dumps({"path": f"f{i}.py", "content": big})}}]})
        msgs.append({"role": "tool", "tool_call_id": f"w{i}", "name": "write_file", "content": big})
    agents._compact(msgs)
    assert sum(agents._size(m) for m in msgs) <= 40_000  # was ~73k
    assert msgs[1]["content"] == "task" and msgs[-1]["content"] == big  # task and recent messages kept
    assert "removed to keep the context small" in msgs[3]["content"]
    old_args = json.loads(msgs[2]["tool_calls"][0]["function"]["arguments"])
    assert old_args["path"] == "f0.py" and old_args["content"].startswith("<3000 chars")  # still valid JSON


def test_coder_deadline_comes_by_step_six_on_big_tasks(tmp_path):
    p, task, ws = _task_ws(tmp_path)
    task["files"] = [f"frontend/src/f{i}.tsx" for i in range(10)]
    spec = develop.coder_spec(p, task, ws, [])
    assert spec.max_steps == 38 and spec.checkpoint(5, 38) is None and "f0.tsx" in spec.checkpoint(6, 38)


def test_a_folder_in_a_tasks_files_counts_once_it_has_files(tmp_path):
    """box1 live test: t1 listed 'data/invoices/'; it could never count as written, so the task failed."""
    ws = Workspace(tmp_path / "ws")
    task = {"id": "t1", "files": ["app/database.py", "data/invoices/"]}
    (ws.root / "app").mkdir(parents=True)
    (ws.root / "app/database.py").write_text("x = 1\n", encoding="utf-8")
    assert develop.missing_files(ws, task) == ["data/invoices/"]
    (ws.root / "data/invoices").mkdir(parents=True)
    assert develop.missing_files(ws, task) == ["data/invoices/"]  # an empty folder isn't written yet
    (ws.root / "data/invoices/INV-1001.txt").write_text("TAX INVOICE\n", encoding="utf-8")
    assert develop.missing_files(ws, task) == []

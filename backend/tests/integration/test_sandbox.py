"""The locked box against hostile code, with the real runner and real containers.

The quick filter would refuse most of this code. These tests go around it on purpose, because the
box has to hold without it. `SANDBOX_RUNTIME=runsc` runs them on gVisor.
"""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from types import ModuleType
from typing import Any

import httpx
import pytest

from rowbridge.agent.model import FakeMapper, MappingRequest, ModelResult, Usage
from rowbridge.core.recipe import PythonCode
from rowbridge.sandbox_client import SandboxClient
from rowbridge.settings import ROOT
from tests.conftest import MakeSettings
from tests.integration.conftest import StartSystem
from tests.unit.test_graph import fields
from tests.unit.test_recipe import mapping

TOKEN = "test-token"
RUNTIME = os.environ.get("SANDBOX_RUNTIME", "runc")


def load_runner() -> ModuleType:
    spec = importlib.util.spec_from_file_location("runner_main", ROOT / "runner" / "main.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["runner_main"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner() -> Iterator[ModuleType]:
    build = ["docker", "build", "--quiet", "--tag", "rowbridge-sandbox", str(ROOT / "sandbox")]
    subprocess.run(build, check=True, capture_output=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("RUNNER_TOKEN", TOKEN)
        patch.setenv("SANDBOX_RUNTIME", RUNTIME)
        patch.setenv("APP_ENV", "development")
        yield load_runner()


@pytest.fixture
async def http(runner: ModuleType) -> AsyncIterator[httpx.AsyncClient]:
    # Each test has its own event loop
    setattr(runner, "boxes", asyncio.Semaphore(runner.BOXES_AT_ONCE))  # noqa: B010
    transport = httpx.ASGITransport(runner.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runner") as client:
        yield client
    assert await asyncio.to_thread(boxes_left) == ""


def boxes_left() -> str:
    command = ["docker", "ps", "--all", "--quiet", "--filter", "name=rb-"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


async def run(http: httpx.AsyncClient, code: str, *rows: dict[str, str]) -> dict[str, Any]:
    job = {"code": code, "rows": list(rows) or [{"a": "x"}]}
    response = await http.post("/run", json=job, headers={"X-Runner-Token": TOKEN}, timeout=60)
    assert response.status_code == 200, response.text
    reply: dict[str, Any] = response.json()
    return reply


async def look(http: httpx.AsyncClient, body: str) -> Any:
    """Runs statements inside the box and returns what they put into `found`."""
    lines = "\n".join(f"    {line}" for line in body.strip().splitlines())
    code = f"import json, os, socket, sys\ndef transform(values):\n    found = {{}}\n{lines}\n"
    reply = await run(http, code + "    return json.dumps(found)[:499]")
    assert reply["failed"] is None, reply
    assert reply["results"][0]["error"] is None, reply
    return json.loads(reply["results"][0]["value"])


async def test_ordinary_code_gives_one_result_for_each_row(http: httpx.AsyncClient) -> None:
    code = "def transform(values):\n    return values['a'].upper() if values['a'] != '-' else None"
    reply = await run(http, code, {"a": "x"}, {"a": "-"}, {"b": "no a"})
    assert reply == {
        "failed": None,
        "results": [
            {"value": "X", "error": None},
            {"value": None, "error": None},
            {"value": None, "error": "KeyError"},
        ],
    }


async def test_there_is_no_network(http: httpx.AsyncClient) -> None:
    found = await look(
        http,
        """
found['up'] = [
    name for _, name in socket.if_nameindex()
    if int(open(f'/sys/class/net/{name}/flags').read(), 16) & 1
]
found['routes'] = open('/proc/net/route').read().splitlines()[1:]
for host, port in [('1.1.1.1', 443), ('172.17.0.1', 22), ('169.254.169.254', 80)]:
    try:
        socket.create_connection((host, port), timeout=2)
        found[host] = 'connected'
    except OSError as problem:
        found[host] = 'blocked'
try:
    socket.getaddrinfo('example.com', 443)
    found['dns'] = 'resolved'
except OSError:
    found['dns'] = 'blocked'
""",
    )
    # Docker on a Mac also lists tunnels that are switched off. Only loopback may be on
    assert found.pop("up") == ["lo"]
    assert found.pop("routes") == []
    assert set(found.values()) == {"blocked"}


async def test_nothing_can_be_written(http: httpx.AsyncClient) -> None:
    found = await look(
        http,
        """
found['written'] = []
for folder, _, _ in os.walk('/'):
    try:
        # Unbuffered, because the message queue folder opens files but takes no writes
        with open(folder + '/x', 'wb', buffering=0) as file:
            file.write(b'x')
        found['written'].append(folder)
    except OSError:
        pass
""",
    )
    assert found == {"written": []}


async def test_it_sees_no_secrets_and_no_host(http: httpx.AsyncClient) -> None:
    found = await look(
        http,
        """
found['env'] = sorted(os.environ)
found['socket'] = os.path.exists('/var/run/docker.sock')
found['ids'] = [os.getuid(), os.getgid()]
found['groups'] = os.getgroups()
status = dict(line.split(':', 1) for line in open('/proc/self/status') if ':' in line)
found['caps'] = [status[name].strip() for name in ('CapEff', 'CapPrm', 'CapBnd')]
found['new_privileges'] = status.get('NoNewPrivs', '1').strip()
found['processes'] = sum(name.isdigit() for name in os.listdir('/proc'))
""",
    )
    names = {"PATH", "HOSTNAME", "HOME", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256"}
    assert set(found["env"]) <= names | {"LC_CTYPE"}
    assert found["socket"] is False
    assert (found["ids"], found["groups"]) == ([65534, 65534], [65534])
    assert {int(cap, 16) for cap in found["caps"]} == {0}
    assert found["new_privileges"] == "1"
    assert found["processes"] <= 2


class TestStopped:
    """Every kind of runaway code ends by itself, and the next job still works."""

    async def test_endless_loops_and_sleeps(self, http: httpx.AsyncClient) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        spinning, sleeping = await asyncio.gather(
            run(http, "def transform(values):\n    while True: pass"),
            run(http, "import time\ndef transform(values):\n    time.sleep(600)"),
        )
        assert spinning["failed"] in {"crashed", "timeout"}
        assert sleeping["failed"] == "timeout"
        assert loop.time() - started < 25

    async def test_a_loop_that_hides_from_the_harness(self, http: httpx.AsyncClient) -> None:
        code = "def transform(values):\n    while True:\n        try:\n            1 / 0\n"
        reply = await run(http, code + "        except BaseException: pass")
        assert reply["failed"] in {"crashed", "timeout"}

    async def test_a_memory_bomb(self, http: httpx.AsyncClient) -> None:
        code = "def transform(values):\n    blocks = []\n    while True:\n"
        reply = await run(http, code + "        blocks.append(bytearray(10_000_000))")
        assert reply["failed"] == "crashed" or reply["results"][0]["error"] == "MemoryError"

    async def test_a_fork_bomb(self, http: httpx.AsyncClient) -> None:
        found = await look(
            http,
            """
import signal
children = []
try:
    for _ in range(200):
        pid = os.fork()
        if pid == 0:
            signal.pause()
        children.append(pid)
except OSError:
    pass
found['children'] = len(children)
for pid in children:
    os.kill(pid, signal.SIGKILL)
""",
        )
        assert 0 < found["children"] < 32
        reply = await run(
            http, "import os\ndef transform(values):\n    while True:\n        os.fork()"
        )
        assert reply["failed"] or reply["results"][0]["error"]

    async def test_huge_output(self, http: httpx.AsyncClient) -> None:
        code = "def transform(values):\n    while True:\n        print('x' * 100_000)"
        # Docker keeps a container open while its output is unread, so stopping it takes care
        replies = await asyncio.gather(*(run(http, code) for _ in range(4)))
        assert [reply["failed"] for reply in replies] == ["too_much_output"] * 4

    async def test_long_values_and_other_types(self, http: httpx.AsyncClient) -> None:
        code = "def transform(values):\n    return {'long': 'x' * 500, 'list': ['x']}[values['a']]"
        reply = await run(http, code, {"a": "long"}, {"a": "list"})
        errors = [result["error"] for result in reply["results"]]
        assert errors == ["bad_result", "not_a_string"]


class TestForgedOutput:
    """Code can write to its own output. It gains nothing that returning a value would not give."""

    async def forge(self, http: httpx.AsyncClient, text: str) -> dict[str, Any]:
        code = f"import os\ndef transform(values):\n    os.write(1, {text.encode()!r})\n"
        return await run(http, code + "    os._exit(0)")

    async def test_the_wrong_number_of_rows(self, http: httpx.AsyncClient) -> None:
        for text in ('[{"value": "a"}, {"value": "b"}]', "[]", "{}", "no json"):
            assert (await self.forge(http, text))["failed"] == "bad_output"
        deep = "import os\ndef transform(values):\n    os.write(1, b'[' * 90_000)\n    os._exit(0)"
        assert (await run(http, deep))["failed"] == "bad_output"

    async def test_strange_values(self, http: httpx.AsyncClient) -> None:
        reply = await self.forge(http, '[{"value": {"a": 1}, "extra": "y"}]')
        assert reply["results"] == [{"value": None, "error": "bad_result"}]


class TestTheService:
    async def test_it_needs_the_token(self, http: httpx.AsyncClient) -> None:
        job = {"code": "", "rows": [{"a": "x"}]}
        for headers in ({}, {"X-Runner-Token": "wrong"}, {"X-Runner-Token": ""}):
            assert (await http.post("/run", json=job, headers=headers)).status_code == 401

    async def test_the_caller_chooses_only_code_and_rows(self, runner: ModuleType) -> None:
        assert set(runner.Job.model_fields) == {"code", "rows"}
        command = runner.box_command("rb-x")
        for flags in (
            "--network none", "--read-only", "--cap-drop ALL",
            "--security-opt no-new-privileges", "--pids-limit 32", "--memory 128m",
            "--memory-swap 128m", "--cpus 0.5", "--user 65534:65534", f"--runtime {RUNTIME}",
        ):  # fmt: skip
            assert flags in " ".join(command)
        assert not {"-v", "--volume", "--mount", "--privileged", "-e", "--env"} & set(command)

    async def test_too_many_rows(self, http: httpx.AsyncClient) -> None:
        job = {"code": "", "rows": [{"a": "x"}] * 501}
        response = await http.post("/run", json=job, headers={"X-Runner-Token": TOKEN})
        assert response.status_code == 422

    async def test_two_boxes_at_most(
        self, runner: ModuleType, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        running = most = 0

        async def box(job: Any) -> Any:
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.02)
            running -= 1
            return runner.Reply()

        monkeypatch.setattr(runner, "run_box", box)
        await asyncio.gather(*(run(http, "x") for _ in range(6)))
        assert most == 2

    async def test_a_box_that_cannot_start_is_not_the_codes_fault(
        self, runner: ModuleType, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(runner, "IMAGE", "rowbridge-no-such-image")
        job = {"code": "", "rows": [{"a": "x"}]}
        response = await http.post("/run", json=job, headers={"X-Runner-Token": TOKEN})
        assert response.status_code == 503

    @pytest.mark.parametrize(
        ("env", "message"),
        [
            ({"APP_ENV": "production", "SANDBOX_RUNTIME": "runc"}, "must be runsc"),
            ({"SANDBOX_RUNTIME": "kata"}, "runc or runsc"),
            ({"RUNNER_TOKEN": ""}, "RUNNER_TOKEN"),
            (
                {"APP_ENV": "production", "SANDBOX_RUNTIME": "runsc", "RUNNER_TOKEN": "change-me"},
                "real value",
            ),
        ],
    )
    def test_it_refuses_to_start_unsafely(
        self, runner: ModuleType, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], message: str
    ) -> None:
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        with pytest.raises(SystemExit, match=message):
            runner.read_config()


async def test_the_worker_and_the_runner_speak_the_same_language(
    runner: ModuleType, http: httpx.AsyncClient, make_settings: MakeSettings
) -> None:
    settings = make_settings(runner_token=TOKEN, runner_url="http://runner")
    op = PythonCode(
        sources=["Phone", "Ext"],
        code="import re\ndef transform(values):\n"
        "    return re.sub(r'\\D', '', values['Phone']) + 'x' + values['Ext']",
    )
    rows = [{"Phone": "(202) 555", "Ext": "7"}, {"Phone": "", "Ext": ""}]
    outcomes = await SandboxClient(settings, http).run(op, rows)
    assert [outcome.value for outcome in outcomes] == ["202555x7", None]


async def test_generated_code_from_question_to_clean_rows(
    http: httpx.AsyncClient, make_settings: MakeSettings, start_system: StartSystem
) -> None:
    """The model writes code, a person approves it once, and the box runs it on every row."""
    code = "def transform(values):\n    return values['Firm'].split('(')[0].strip() or None"

    class Coder(FakeMapper):
        async def propose(self, req: MappingRequest) -> ModelResult:
            assert req.allow_python
            proposal = fields(
                signup_date=None,
                company=mapping("company", PythonCode(sources=["Firm"], code=code)),
            )
            return ModelResult(proposal, Usage(self.name))

    sandbox = SandboxClient(make_settings(runner_token=TOKEN, runner_url="http://runner"), http)
    data = "Mail,Given,Firm\nana@example.com,Ana,Acme (old)\nbo@example.com,Bo,Bolt\n"
    async with (
        start_system(Coder(), sandbox, allow_python_ops=True) as system,
        system.visitor() as visitor,
    ):
        view = await visitor.after_work((await visitor.upload(data)).json()["id"])
        (question,) = view["questions"]
        assert (question["kind"], question["code"]) == ("approve_code", code)
        assert question["examples"][0] == {"before": "Acme (old)", "after": "Acme"}
        view = await visitor.answer(view, company="approve")
        assert view["status"] == "ready"
        rows = await visitor.rows(view["id"])
        assert [row["clean"]["company"] for row in rows] == ["Acme", "Bolt"]

        # Approved once, so the next file with these columns brings no second question
        view = await visitor.after_work((await visitor.upload(data)).json()["id"])
        assert (view["status"], view["reused_recipe"]) == ("ready", True)

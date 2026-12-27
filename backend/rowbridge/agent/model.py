"""The model behind the agent: Claude, Gemini, Groq, recorded replies, or fixed answers."""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from typing import Any, Protocol

import anthropic
import httpx
from pydantic import BaseModel, ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_result,
    stop_after_attempt,
    wait_exponential_jitter,
)

from rowbridge.agent.prompts import PROMPT_VERSION, SYSTEM_PROMPT, mapping_message, repair_message
from rowbridge.core.apply import FieldErrors
from rowbridge.core.heuristics import match_by_name
from rowbridge.core.profile import FileProfile
from rowbridge.core.recipe import (
    Confidence,
    FieldMapping,
    PythonCode,
    Recipe,
    SafeOp,
    fingerprint,
    fit_columns,
    make_recipe,
)
from rowbridge.settings import SAMPLES, Settings

MAX_OUTPUT_TOKENS = 16000
MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    """US dollars for a million tokens. Longer prompts can cost more."""

    input: Decimal
    output: Decimal
    long_input: Decimal | None = None
    long_output: Decimal | None = None
    long_from: int = 100_000

    def cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        is_long = self.long_input is not None and input_tokens > self.long_from
        rate_in = (self.long_input if is_long else None) or self.input
        rate_out = (self.long_output if is_long else None) or self.output
        return (rate_in * input_tokens + rate_out * output_tokens) / MILLION


PRICES = {
    "claude-opus-5-6": Price(Decimal("4.00"), Decimal("20.00")),
    "claude-sonnet-5-6": Price(Decimal("2.00"), Decimal("10.00")),
    "claude-haiku-5-5": Price(
        Decimal("0.10"), Decimal("0.50"), long_input=Decimal("0.50"), long_output=Decimal("2.50")
    ),
    # Google's paid prices, from 1 January 2027 where they change. A free key is billed nothing,
    # but its calls count in the budgets at these prices, so the budgets still limit them
    "gemini-3.8-flash": Price(Decimal("1.50"), Decimal("7.50")),
    "gemini-3.5-flash-lite": Price(Decimal("0.30"), Decimal("2.50")),
    # Groq's paid prices, counted the same way
    "openai/gpt-oss-120b": Price(Decimal("0.33"), Decimal("0.71")),
    "openai/gpt-oss-20b": Price(Decimal("0.17"), Decimal("0.36")),
}


class MappingProposal(BaseModel):
    fields: list[FieldMapping]


class SafeFieldMapping(BaseModel):
    """`FieldMapping` without the `python` operation."""

    target: str
    op: SafeOp
    confidence: Confidence
    evidence: str
    alternatives: list[str]


class SafeMappingProposal(BaseModel):
    fields: list[SafeFieldMapping]


type Proposal = MappingProposal | SafeMappingProposal


@dataclass(frozen=True)
class MappingRequest:
    profile: FileProfile
    allow_python: bool

    purpose = "propose"

    @property
    def message(self) -> str:
        return mapping_message(self.profile)


@dataclass(frozen=True)
class RepairRequest:
    profile: FileProfile
    allow_python: bool
    previous: Sequence[FieldMapping]
    failing: dict[str, FieldErrors]

    purpose = "repair"

    @property
    def message(self) -> str:
        return repair_message(self.profile, self.previous, self.failing)


type ModelRequest = MappingRequest | RepairRequest


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    milliseconds: int = 0
    cost: Decimal = Decimal(0)


@dataclass(frozen=True)
class ModelResult:
    mappings: list[FieldMapping]
    usage: Usage


class ModelUnusable(Exception):
    """The model gave nothing that can be used. `reason` is a short code, never file content."""

    def __init__(self, reason: str, usage: Usage) -> None:
        super().__init__(reason)
        self.reason = reason
        self.usage = usage

    @property
    def is_outage(self) -> bool:
        """The API could not be reached or refused the call. It says nothing about the model."""
        return self.reason == "connection" or self.reason.startswith("http_")


class MapperModel(Protocol):
    @property
    def name(self) -> str: ...

    async def propose(self, req: MappingRequest) -> ModelResult: ...

    async def repair(self, req: RepairRequest) -> ModelResult: ...

    def highest_cost(self, req: ModelRequest) -> Decimal:
        """The most one call can cost, to reserve before making it."""
        ...


def check_price(model: str) -> None:
    if model not in PRICES:
        raise ValueError(f"there is no price for the model {model!r}, so no budget would hold")


def most_a_call_costs(model: str, req: ModelRequest) -> Decimal:
    # No text has more tokens than bytes. Names and values in other alphabets come close to
    # one for two, so a third of the bytes would be too low for them
    text_bytes = len((SYSTEM_PROMPT + req.message).encode())
    return PRICES[model].cost(text_bytes // 2 + 4000, MAX_OUTPUT_TOKENS)


def make_usage(model: str, started: float, input_tokens: int = 0, output_tokens: int = 0) -> Usage:
    return Usage(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        milliseconds=round((perf_counter() - started) * 1000),
        cost=PRICES[model].cost(input_tokens, output_tokens),
    )


class ClaudeMapper:
    def __init__(
        self, api_key: str, model: str, effort: str, client: anthropic.AsyncAnthropic | None = None
    ) -> None:
        check_price(model)
        self.name = model
        self.effort: Any = effort
        self.client = client or anthropic.AsyncAnthropic(api_key=api_key)

    async def propose(self, req: MappingRequest) -> ModelResult:
        return await self._ask(req)

    async def repair(self, req: RepairRequest) -> ModelResult:
        return await self._ask(req)

    def highest_cost(self, req: ModelRequest) -> Decimal:
        return most_a_call_costs(self.name, req)

    async def _ask(self, req: ModelRequest) -> ModelResult:
        started = perf_counter()

        def usage(input_tokens: int = 0, output_tokens: int = 0) -> Usage:
            return make_usage(self.name, started, input_tokens, output_tokens)

        output_format: type[Proposal] = MappingProposal if req.allow_python else SafeMappingProposal
        try:
            response = await self.client.messages.parse(
                model=self.name,
                max_tokens=MAX_OUTPUT_TOKENS,
                output_config={"effort": self.effort},
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": req.message}],
                output_format=output_format,
            )
        except (ValidationError, json.JSONDecodeError) as problem:
            # The reply came but did not parse, so its size is unknown. Assume the largest
            cost = self.highest_cost(req)
            raise ModelUnusable("invalid_output", Usage(self.name, cost=cost)) from problem
        except anthropic.APIStatusError as problem:
            raise ModelUnusable(f"http_{problem.status_code}", usage()) from problem
        except anthropic.APIError as problem:
            raise ModelUnusable("connection", usage()) from problem
        used = usage(response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason != "end_turn":
            raise ModelUnusable(response.stop_reason or "no_stop_reason", used)
        proposal = response.parsed_output
        if not isinstance(proposal, MappingProposal | SafeMappingProposal):
            raise ModelUnusable("empty_output", used)
        mappings = [FieldMapping.model_validate(m.model_dump()) for m in proposal.fields]
        return ModelResult(mappings, used)


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS = {"openai/gpt-oss-120b", "openai/gpt-oss-20b"}
HTTP_SECONDS = 60
MOST_WAIT_SECONDS = 60


def plain_schema(node: Any) -> Any:
    """The same JSON Schema, in the keywords that Gemini and Groq enforce."""
    if isinstance(node, list):
        return [plain_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    plain = {key: plain_schema(value) for key, value in node.items() if key != "discriminator"}
    if "oneOf" in plain:
        plain["anyOf"] = plain.pop("oneOf")
    if "const" in plain:
        plain["enum"] = [plain.pop("const")]
    return plain


class _GeminiPart(BaseModel):
    text: str = ""
    thought: bool = False


class _GeminiContent(BaseModel):
    parts: list[_GeminiPart] = []


class _GeminiCandidate(BaseModel):
    content: _GeminiContent = _GeminiContent()
    finishReason: str = "no_stop_reason"


class _GeminiUsage(BaseModel):
    promptTokenCount: int = 0
    candidatesTokenCount: int = 0
    thoughtsTokenCount: int = 0


class _GeminiReply(BaseModel):
    candidates: list[_GeminiCandidate] = []
    usageMetadata: _GeminiUsage = _GeminiUsage()


def _is_busy(response: httpx.Response) -> bool:
    return response.status_code == 429 or response.status_code >= 500


def _wait_seconds(state: RetryCallState) -> float:
    response = state.outcome.result() if state.outcome else None
    asked = response.headers.get("Retry-After", "") if response is not None else ""
    if asked.isdigit():
        return min(int(asked) + 1, MOST_WAIT_SECONDS)
    return wait_exponential_jitter(multiplier=2, max=15)(state)


class HttpMapper:
    """What the providers without an SDK share. They need no other package."""

    def __init__(
        self, api_key: str, model: str, effort: str, client: httpx.AsyncClient | None = None
    ) -> None:
        check_price(model)
        self.name = model
        self.effort = effort
        self.api_key = api_key
        self.client = client or httpx.AsyncClient(timeout=HTTP_SECONDS)

    async def propose(self, req: MappingRequest) -> ModelResult:
        return await self._ask(req)

    async def repair(self, req: RepairRequest) -> ModelResult:
        return await self._ask(req)

    def highest_cost(self, req: ModelRequest) -> Decimal:
        return most_a_call_costs(self.name, req)

    async def _ask(self, req: ModelRequest) -> ModelResult:
        raise NotImplementedError

    async def _send(
        self, url: str, headers: dict[str, str], body: dict[str, Any], req: ModelRequest
    ) -> tuple[bytes, float]:
        """The answer, and when the call that got it began. Waiting is not the model's time."""

        started = perf_counter()

        async def post() -> httpx.Response:
            nonlocal started
            started = perf_counter()
            return await self.client.post(url, json=body, headers=headers)

        # There is no SDK here to try again when the provider is busy. A refused call costs nothing
        retrying = AsyncRetrying(
            retry=retry_if_result(_is_busy),
            stop=stop_after_attempt(4),
            wait=_wait_seconds,
            retry_error_callback=lambda state: state.outcome.result() if state.outcome else None,
        )
        try:
            response: httpx.Response = await retrying(post)
        except httpx.HTTPError as problem:
            raise ModelUnusable("connection", make_usage(self.name, started)) from problem
        if response.status_code == 400 and "json_validate_failed" in response.text:
            # Groq's word for a model that broke the schema. The size of its reply is not told
            raise ModelUnusable("invalid_output", Usage(self.name, cost=self.highest_cost(req)))
        if response.status_code == 413:
            # The file does not fit the key's limit, and will not later. That is no outage
            raise ModelUnusable("too_large", make_usage(self.name, started))
        if response.status_code != 200:
            raise ModelUnusable(f"http_{response.status_code}", make_usage(self.name, started))
        return response.content, started

    def _read[Reply: BaseModel](
        self, kind: type[Reply], content: bytes, req: ModelRequest
    ) -> Reply:
        try:
            return kind.model_validate_json(content)
        except ValidationError as problem:
            # Its size is unknown. Assume the largest
            cost = self.highest_cost(req)
            raise ModelUnusable("invalid_output", Usage(self.name, cost=cost)) from problem


def output_format_for(req: ModelRequest) -> type[Proposal]:
    return MappingProposal if req.allow_python else SafeMappingProposal


def parse_proposal(text: str, req: ModelRequest, used: Usage) -> ModelResult:
    try:
        proposal = output_format_for(req).model_validate_json(text)
        mappings = [FieldMapping.model_validate(m.model_dump()) for m in proposal.fields]
    except ValidationError as problem:
        raise ModelUnusable("invalid_output", used) from problem
    return ModelResult(mappings, used)


class GeminiMapper(HttpMapper):
    async def _ask(self, req: ModelRequest) -> ModelResult:
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": req.message}]}],
            "generationConfig": {
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
                "thinkingConfig": {"thinkingLevel": self.effort},
                "responseMimeType": "application/json",
                "responseJsonSchema": plain_schema(output_format_for(req).model_json_schema()),
            },
        }
        url = f"{GEMINI_URL}/{self.name}:generateContent"
        headers = {"x-goog-api-key": self.api_key}
        content, started = await self._send(url, headers, body, req)
        reply = self._read(_GeminiReply, content, req)
        tokens = reply.usageMetadata
        # Thinking is billed as output
        output_tokens = tokens.candidatesTokenCount + tokens.thoughtsTokenCount
        used = make_usage(self.name, started, tokens.promptTokenCount, output_tokens)
        if not reply.candidates:
            raise ModelUnusable("empty_output", used)
        candidate = reply.candidates[0]
        if candidate.finishReason != "STOP":
            raise ModelUnusable(candidate.finishReason.lower(), used)
        text = "".join(part.text for part in candidate.content.parts if not part.thought)
        return parse_proposal(text, req, used)


def closed_schema(node: Any) -> Any:
    """Every object closed and every key required, which Groq's strict mode asks for."""
    if isinstance(node, list):
        return [closed_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    closed = {key: closed_schema(value) for key, value in node.items()}
    if closed.get("type") == "object":
        closed["additionalProperties"] = False
        closed["required"] = list(closed["properties"])
    return closed


class _GroqMessage(BaseModel):
    content: str | None = None


class _GroqChoice(BaseModel):
    message: _GroqMessage
    finish_reason: str


class _GroqUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int


class _GroqReply(BaseModel):
    choices: list[_GroqChoice]
    usage: _GroqUsage


class GroqMapper(HttpMapper):
    """Open models that Groq runs. A free key allows 8,000 tokens a minute, so it often waits."""

    async def _ask(self, req: ModelRequest) -> ModelResult:
        schema = closed_schema(plain_schema(output_format_for(req).model_json_schema()))
        body = {
            "model": self.name,
            "max_completion_tokens": MAX_OUTPUT_TOKENS,
            "reasoning_effort": self.effort,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": req.message},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "mapping", "strict": True, "schema": schema},
            },
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        content, started = await self._send(GROQ_URL, headers, body, req)
        reply = self._read(_GroqReply, content, req)
        # Reasoning is already in the completion tokens
        tokens = reply.usage
        used = make_usage(self.name, started, tokens.prompt_tokens, tokens.completion_tokens)
        if not reply.choices:
            raise ModelUnusable("empty_output", used)
        choice = reply.choices[0]
        if choice.finish_reason != "stop":
            raise ModelUnusable(choice.finish_reason, used)
        return parse_proposal(choice.message.content or "", req, used)


class Recording(BaseModel):
    """One saved reply. The file name is the request's key."""

    model: str
    prompt_version: str
    unusable: str | None = None
    """Why the model gave nothing usable. Kept too, or replays would look better than life."""
    mappings: list[FieldMapping] = []
    input_tokens: int
    output_tokens: int
    milliseconds: int
    cost_usd: Decimal

    @property
    def usage(self) -> Usage:
        return Usage(
            self.model, self.input_tokens, self.output_tokens, self.milliseconds, self.cost_usd
        )


class RecordedMapper:
    """Replays saved replies. With a live model behind it, it saves the ones it lacks."""

    def __init__(
        self, root: Path, model: str, effort: str, live: MapperModel | None = None
    ) -> None:
        # Groq's model names hold a slash
        self.folder = root / f"{model.replace('/', '-')}-{effort}"
        self.name = model
        self.effort = effort
        self.live = live

    def is_empty(self) -> bool:
        return not any(self.folder.glob("*.json"))

    async def propose(self, req: MappingRequest) -> ModelResult:
        return await self._replay(req)

    async def repair(self, req: RepairRequest) -> ModelResult:
        return await self._replay(req)

    def highest_cost(self, req: ModelRequest) -> Decimal:
        saved = self._saved(req)
        if self.live is None or (saved and not saved.unusable):
            return Decimal(0)
        return self.live.highest_cost(req)

    def _path(self, req: ModelRequest) -> Path:
        key = [PROMPT_VERSION, self.name, self.effort, req.allow_python, req.message]
        digest = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
        return self.folder / f"{digest}.json"

    def _saved(self, req: ModelRequest) -> Recording | None:
        path = self._path(req)
        if not path.exists():
            return None
        return Recording.model_validate_json(path.read_text(encoding="utf-8"))

    async def _replay(self, req: ModelRequest) -> ModelResult:
        saved = self._saved(req)
        if saved and not saved.unusable:
            return ModelResult(saved.mappings, saved.usage)
        if self.live is None:
            if saved and saved.unusable:
                raise ModelUnusable(saved.unusable, saved.usage)
            raise ModelUnusable("not_recorded", Usage(self.name))
        # An unusable reply is asked for again, as the app does, and its cost stays on the bill
        before = saved.usage if saved else Usage(self.name)
        try:
            if isinstance(req, MappingRequest):
                result = await self.live.propose(req)
            else:
                result = await self.live.repair(req)
        except ModelUnusable as problem:
            if not problem.is_outage:
                self._save(req, before, problem.usage, [], problem.reason)
            raise
        self._save(req, before, result.usage, result.mappings, None)
        return result

    def _save(
        self,
        req: ModelRequest,
        before: Usage,
        usage: Usage,
        mappings: list[FieldMapping],
        unusable: str | None,
    ) -> None:
        recording = Recording(
            model=self.name,
            prompt_version=PROMPT_VERSION,
            unusable=unusable,
            mappings=mappings,
            input_tokens=before.input_tokens + usage.input_tokens,
            output_tokens=before.output_tokens + usage.output_tokens,
            milliseconds=before.milliseconds + usage.milliseconds,
            cost_usd=before.cost + usage.cost,
        )
        self.folder.mkdir(parents=True, exist_ok=True)
        text = recording.model_dump_json(indent=1) + "\n"
        self._path(req).write_text(text, encoding="utf-8")


def sample_recipes(folder: Path = SAMPLES / "recipes") -> dict[str, list[FieldMapping]]:
    """The saved mappings of the demo files, by the fingerprint of their columns."""
    recipes = {}
    for path in sorted(folder.glob("*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        fields = [FieldMapping.model_validate(field) for field in saved["fields"]]
        recipes[fingerprint(saved["columns"])] = fields
    return recipes


def sample_answer(profile: FileProfile) -> list[FieldMapping] | None:
    saved = sample_recipes().get(fingerprint(profile.names))
    return fit_columns(saved, profile.names) if saved else None


class FakeMapper:
    """No model at all: saved answers for the demo files, name matching for any other file."""

    name = "fake"

    async def propose(self, req: MappingRequest) -> ModelResult:
        mappings = sample_answer(req.profile) or match_by_name(req.profile).fields
        return ModelResult(list(mappings), Usage(self.name))

    async def repair(self, req: RepairRequest) -> ModelResult:
        return ModelResult(list(req.previous), Usage(self.name))

    def highest_cost(self, req: ModelRequest) -> Decimal:
        return Decimal(0)


def live_mapper(settings: Settings, model: str, effort: str) -> MapperModel:
    """The provider follows from the model's name."""
    mapper: type[ClaudeMapper | GeminiMapper | GroqMapper]
    if model.startswith("gemini-"):
        mapper, secret, name = GeminiMapper, settings.gemini_api_key, "GEMINI_API_KEY"
    elif model in GROQ_MODELS:
        mapper, secret, name = GroqMapper, settings.groq_api_key, "GROQ_API_KEY"
    else:
        mapper, secret, name = ClaudeMapper, settings.anthropic_api_key, "ANTHROPIC_API_KEY"
    key = secret.get_secret_value()
    if not key:
        raise ValueError(f"{name} is needed to ask {model}. Put it in .env")
    return mapper(key, model, effort)


def make_mapper(settings: Settings, recordings: Path) -> MapperModel:
    if settings.llm_mode == "fake":
        return FakeMapper()
    live = None
    if settings.llm_mode in {"live", "record"}:
        live = live_mapper(settings, settings.mapper_model, settings.mapper_effort)
        if settings.llm_mode == "live":
            return live
    return RecordedMapper(recordings, settings.mapper_model, settings.mapper_effort, live)


def usable_recipe(result: ModelResult, req: ModelRequest) -> Recipe:
    """Checks a reply against the file. Raises pydantic's ValidationError when it does not fit."""
    if not req.allow_python and any(isinstance(m.op, PythonCode) for m in result.mappings):
        raise ModelUnusable("python_not_allowed", result.usage)
    return make_recipe(result.mappings, req.profile.names)

"""One door to the AI: every call is costed, logged and held under the spending limit."""
import logging
import time
from decimal import Decimal

from django.conf import settings
from django.db.models import Sum
from pydantic import ValidationError

from agent.models import AICall, Config

from . import activity

log = logging.getLogger(__name__)

# USD per million tokens: input, output, cache read, cache write. Checked 2026-12.
PRICES = {
    "claude-opus-5-6": ("4", "20", "0.20", "5"),
    "claude-sonnet-5-6": ("2", "10", "0.10", "2.50"),
    "claude-haiku-5-5": ("0.10", "0.50", "0.01", "0.125"),
    # Models a declined request may fall back to.
    "claude-opus-5-5": ("4", "20", "0.20", "5"),
    "claude-opus-5": ("5", "25", "0.50", "6.25"),
    "claude-opus-4-8": ("5", "25", "0.50", "6.25"),
    "claude-sonnet-5-5": ("2", "10", "0.10", "2.50"),
    "claude-sonnet-5": ("2", "10", "0.20", "2.50"),
}
MODEL_CHOICES = ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"]


class AIError(Exception):
    """The AI gave no usable answer."""


class AIUnavailable(AIError):
    """Key, billing or connection problem: stop the worker, do not blame the job."""


class Interrupted(AIUnavailable):
    """The connection broke during an answer."""


class SpendLimitReached(AIUnavailable):
    pass


def total_spend():
    return AICall.objects.aggregate(s=Sum("cost"))["s"] or Decimal(0)


def price(model, usage):
    p_in, p_out, p_read, p_write = (Decimal(x) for x in PRICES.get(model, PRICES["claude-opus-4-8"]))
    return (usage["in"] * p_in + usage["out"] * p_out + usage["read"] * p_read + usage["write"] * p_write) / 1_000_000


# How each result reads in the log.
SUMMARY = {
    "score": lambda r: f"Fit {r.score}",
    "resume": lambda r: f"Draft written, covers {sum(bool(x.fact_ids) for x in r.requirements)} of {len(r.requirements)} requirements",
    "letter": lambda r: "Cover letter written" + (f", {len(r.answers)} questions answered" if r.answers else ""),
    "match": lambda r: f"{len(r.matches)} questions matched to your saved answers",
    "parse_resume": lambda r: f"Found {len(r.experience)} jobs and {len(r.skills)} skills",
}


def ask(step, system, user, schema, *, model, context=None, application=None, job=None, effort="medium"):
    limit = Config.load().spend_limit
    if total_spend() >= limit:
        raise SpendLimitReached(f"AI spending limit of ${limit} reached. Raise it in Settings to continue.")
    if settings.LLM_PROVIDER == "demo":
        from . import demo_llm
        with _line(step, system, user, application, job) as line:
            result = demo_llm.answer(step, context or {})
            line.call = AICall.objects.create(step=step, model="demo", application=application, job=job)
            line.got, line.text = result.model_dump_json(indent=2), SUMMARY[step](result)
        return result
    # Schema and JSON failures can succeed on a second try; the SDK does not retry them.
    # The same goes for a connection that breaks during an answer.
    for attempt in (1, 2):
        try:
            result, why = _attempt(step, system, user, schema, model, application, job, effort)
        except Interrupted as e:
            if attempt == 2:
                raise
            result, why = None, str(e)
        if result is not None:
            return result
        log.warning("AI step %s attempt %s failed: %s", step, attempt, why)
    raise AIError(f"No usable AI answer for step '{step}': {why}")


def _attempt(step, system, user, schema, model, application, job, effort):
    with _line(step, system, user, application, job) as line:
        result, why = _call(step, system, user, schema, model, application, job, effort, line)
        line.text = SUMMARY[step](result) if result is not None else f"No usable answer: {why}"
        if result is None:
            line.state = "failed"
    return result, why


def _line(step, system, user, application, job):
    return activity.doing(activity.AI_STAGE[step], job=job, application=application, sent=f"{system}\n\n{user}")


def _copy(message, line):
    line.thinking = "\n\n".join(b.thinking for b in message.content if b.type == "thinking" and b.thinking)
    line.got = "\n\n".join(b.text for b in message.content if b.type == "text")


def _bill(row, message, at_least=0):
    u = message.usage
    usage = {"in": u.input_tokens or 0, "out": max(u.output_tokens or 0, at_least),
             "read": u.cache_read_input_tokens or 0, "write": u.cache_creation_input_tokens or 0}
    row.model = message.model
    row.tokens_in, row.tokens_out = usage["in"] + usage["write"], usage["out"]
    row.tokens_cached = usage["read"]
    row.cost = price(message.model, usage)


def _follow(stream, row, line):
    """Copy the answer into the log about twice a second while it is written. Returns the finished message."""
    import anthropic
    import httpx2  # what the SDK uses underneath
    shown = 0
    try:
        for _ in stream:
            if time.monotonic() - shown > 0.5:
                _copy(stream.current_message_snapshot, line)
                activity.show(line)
                shown = time.monotonic()
        r = stream.get_final_message()
    except (anthropic.AnthropicError, httpx2.HTTPError, AssertionError) as e:
        try:
            part = stream.current_message_snapshot
        except AssertionError:
            part = None
        if part:  # it was paid for, so it counts towards the limit; the exact output count never arrived
            _copy(part, line)
            _bill(row, part, at_least=len(line.thinking + line.got) // 3)
            row.save()
            line.call = row
        raise Interrupted(f"The connection to Claude broke during an answer: {e or 'no answer arrived'}") from e
    _copy(r, line)
    return r


def _call(step, system, user, schema, model, application, job, effort, line):
    import anthropic

    kwargs = {}
    if not model.startswith("claude-haiku"):  # Haiku has no server-side fallback
        kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    row = AICall(step=step, model=model, application=application, job=job, ok=False)
    try:
        client = anthropic.Anthropic(timeout=300.0)
        # Streamed so the log can show the words as they arrive. We validate the JSON ourselves, so tokens are logged even when it is bad.
        with client.beta.messages.stream(
                model=model, max_tokens=16000, system=system,
                messages=[{"role": "user", "content": user}],
                thinking={"type": "adaptive", "display": "summarized"},  # the summary goes to the log
                output_config={"effort": effort, "format": {
                    "type": "json_schema", "schema": anthropic.transform_schema(schema)}},
                **kwargs) as stream:
            r = _follow(stream, row, line)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.PaymentRequiredError) as e:
        raise AIUnavailable(f"Claude API refused the key or billing: {e}") from e
    except anthropic.BadRequestError as e:
        raise AIUnavailable(f"Claude API rejected the request: {e}") from e
    except anthropic.APIConnectionError as e:
        raise AIUnavailable(f"Could not reach the Claude API: {e}") from e
    except anthropic.APIStatusError as e:
        raise AIUnavailable(f"Claude API error: {e}") from e
    except anthropic.AnthropicError as e:  # includes a missing key
        raise AIUnavailable(f"Claude API is not set up: {e}") from e
    except TypeError as e:  # how the SDK reports that it found no key at all
        if "authentication" not in str(e):
            raise
        raise AIUnavailable("No Claude API key is set. Add ANTHROPIC_API_KEY, restart, and try again.") from e
    _bill(row, r)
    line.call = row
    result, why = None, f"stopped with {r.stop_reason}"
    if r.stop_reason == "end_turn":
        text = next((b.text for b in reversed(r.content) if b.type == "text"), "")
        try:
            result, why = schema.model_validate_json(text), ""
        except ValidationError as e:
            why = f"answer did not match the expected shape ({e.error_count()} errors)"
    row.ok = result is not None
    row.save()
    return result, why

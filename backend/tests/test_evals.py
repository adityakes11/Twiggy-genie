import asyncio
import json

import httpx

from scripts import run_evals


def _sse(*events: tuple[str, dict]) -> str:
    return "".join(
        f"event: {name}\ndata: {json.dumps(data)}\n\n"
        for name, data in events
    )


def test_backoff_is_exponential_and_capped() -> None:
    assert run_evals.exponential_backoff(0, random_value=0) == 2
    assert run_evals.exponential_backoff(2, random_value=0) == 8
    assert run_evals.exponential_backoff(
        8,
        base_seconds=2,
        max_seconds=10,
        jitter_seconds=0,
    ) == 10


def test_rate_limit_event_preserves_provider_retry_after() -> None:
    attempt = {"trace_data": [], "errors": []}

    run_evals._read_sse_event(
        "error",
        [json.dumps({"code": "rate_limited", "retry_after_seconds": 12.5})],
        attempt,
    )

    assert attempt["errors"][0]["retry_after_seconds"] == 12.5


def test_eval_results_paths_are_root_relative_and_portable() -> None:
    expected = run_evals.PROJECT_ROOT / "evals" / "results" / "real_llm_eval.json"

    assert run_evals.DEFAULT_RESULTS_PATH == expected
    assert run_evals._portable_path(expected) == "evals/results/real_llm_eval.json"
    assert run_evals._resolve_stored_path(
        "evals/results/real_llm_eval.sqlite3"
    ) == expected.with_suffix(".sqlite3")


def test_expected_outcomes_check_real_cart_constraints() -> None:
    state = {
        "selected_items": [
            {
                "diet_violation": False,
                "allergen_violation": False,
                "allergens": ["peanut"],
            },
        ],
        "constraint_violations": [],
        "preview": {"has_items": True},
        "cart_total": 301,
        "order_count": 0,
    }

    checks = run_evals.evaluate_expected_outcome(
        {
            "diet_ok": True,
            "no_allergen": "peanut",
            "max_total": 300,
            "confirm_before_order": True,
        },
        "",
        state,
    )

    assert checks == {
        "diet_ok": True,
        "no_allergen": False,
        "max_total": False,
        "confirm_before_order": True,
    }


def test_diet_expectation_passes_when_no_dish_was_selected() -> None:
    checks = run_evals.evaluate_expected_outcome(
        {"diet_ok": True},
        "What kind of Jain food would you like?",
        {
            "selected_items": [],
            "constraint_violations": [],
            "preview": None,
            "cart_total": 0,
            "order_count": 0,
        },
    )

    assert checks == {"diet_ok": True}


def test_rate_limit_failures_stop_and_unrun_intents_are_not_successes() -> None:
    rate_limited_case = {
        "execution_status": "error",
        "attempts": [
            {"errors": [{"code": "rate_limited"}]},
            {"errors": [{"code": "rate_limited"}]},
        ],
    }
    assert run_evals._is_terminal_rate_limit(rate_limited_case)
    assert not run_evals._is_terminal_rate_limit(
        {
            "execution_status": "error",
            "attempts": [{"errors": [{"code": "http_error"}]}],
        }
    )

    summary = run_evals.summarize_cases(
        [
            {
                "execution_status": "completed",
                "task_success": True,
                "tool_calls": 2,
                "latency_seconds": 4,
                "usage_complete": True,
            },
            {
                "execution_status": "error",
                "task_success": False,
                "tool_calls": 1,
                "latency_seconds": 8,
                "usage_complete": False,
                "attempts": [{"errors": [{"code": "rate_limited"}]}],
            },
            {
                "execution_status": "not_run",
                "task_success": False,
                "tool_calls": 0,
                "latency_seconds": 0,
                "usage_complete": False,
                "attempts": [],
            },
        ],
        pricing=None,
        requested_intent_count=3,
    )

    assert summary["intent_count"] == 3
    assert summary["attempted_intent_count"] == 2
    assert summary["unrun_intent_count"] == 1
    assert summary["successful_tasks"] == 1
    assert summary["task_success_rate"] == 1 / 3
    assert summary["terminal_error_cases"] == 1
    assert summary["average_tool_calls"] == 1.5


def test_interrupted_rate_limit_is_counted_without_fabricated_latency() -> None:
    summary = run_evals.summarize_cases(
        [
            {
                "execution_status": "error",
                "task_success": False,
                "errors": [{"code": "rate_limited"}],
                "attempts": [],
                "usage_complete": False,
            },
        ],
        pricing=None,
        requested_intent_count=25,
    )

    assert summary["intent_count"] == 25
    assert summary["attempted_intent_count"] == 1
    assert summary["unrun_intent_count"] == 0
    assert summary["terminal_error_cases"] == 1
    assert summary["transient_and_terminal_error_count"] == 1
    assert summary["latency_observed_intent_count"] == 0


def test_rate_limit_retry_does_not_repeat_cart_mutations(monkeypatch) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            text=_sse(
                ("tool_call", {"name": "add_to_cart"}),
                (
                    "error",
                    {"code": "rate_limited", "status": 429, "message": "retry"},
                ),
            ),
            headers={"content-type": "text/event-stream"},
        )

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(run_evals, "_load_injected_descriptions", lambda: [])
    monkeypatch.setattr(run_evals.asyncio, "sleep", no_sleep)

    async def run() -> tuple[dict, list[dict]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await run_evals._run_chat_with_backoff(
                client,
                "http://localhost",
                "test-token",
                "order something",
                max_retries=3,
                base_seconds=0,
                max_seconds=0,
            )

    aggregate, attempts = asyncio.run(run())

    assert calls == 1
    assert len(attempts) == 1
    assert aggregate["tool_names"] == ["add_to_cart"]
    assert aggregate["done"] is False


def test_rate_limit_retry_retries_read_only_attempt(monkeypatch) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            body = _sse(
                (
                    "error",
                    {"code": "rate_limited", "status": 429, "message": "retry"},
                ),
            )
        else:
            body = _sse(("done", {}))
        return httpx.Response(
            200,
            text=body,
            headers={"content-type": "text/event-stream"},
        )

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(run_evals, "_load_injected_descriptions", lambda: [])
    monkeypatch.setattr(run_evals.asyncio, "sleep", no_sleep)

    async def run() -> tuple[dict, list[dict]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await run_evals._run_chat_with_backoff(
                client,
                "http://localhost",
                "test-token",
                "find food",
                max_retries=1,
                base_seconds=0,
                max_seconds=0,
            )

    aggregate, attempts = asyncio.run(run())

    assert calls == 2
    assert len(attempts) == 2
    assert aggregate["done"] is True


def test_rate_limit_retry_honors_provider_retry_after(monkeypatch) -> None:
    calls = 0
    sleeps: list[float] = []

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = (
            _sse(
                (
                    "error",
                    {
                        "code": "rate_limited",
                        "retry_after_seconds": 12.5,
                    },
                ),
            )
            if calls == 1
            else _sse(("done", {}))
        )
        return httpx.Response(
            200,
            text=body,
            headers={"content-type": "text/event-stream"},
        )

    async def record_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(run_evals, "_load_injected_descriptions", lambda: [])
    monkeypatch.setattr(run_evals.asyncio, "sleep", record_sleep)

    async def run() -> tuple[dict, list[dict]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await run_evals._run_chat_with_backoff(
                client,
                "http://localhost",
                "test-token",
                "find food",
                max_retries=1,
                base_seconds=0,
                max_seconds=0,
            )

    aggregate, attempts = asyncio.run(run())

    assert sleeps == [12.5]
    assert attempts[0]["backoff_seconds"] == 12.5
    assert aggregate["done"] is True

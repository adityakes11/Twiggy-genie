import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import get_db
from app.database import Base
from app.main import app
from app import mcp_server
from app.mcp_server import token_verifier
from app.models import (
    FoodOrder,
    OrderConfirmation,
    OrderSessionConstraints,
    Restaurant,
    User,
    UserToken,
)
from app.seed import DATA_DIR


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class _TestClientHTTPTransport(httpx.AsyncBaseTransport):
    def __init__(self, client: TestClient):
        self.client = client

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        response = await asyncio.to_thread(
            self.client.request,
            request.method,
            str(request.url),
            headers=dict(request.headers),
            content=body,
        )
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            content=response.content,
            request=request,
        )


def test_signup_login_profile_and_eval_token_contract(commerce_client) -> None:
    client, _, _, engine = commerce_client
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": " Genie.User@example.test ",
            "password": "a-strong-password",
            "address": "12 Example Road",
            "city": "bengaluru",
            "diet": "veg",
            "allergens": [" PEANUT "],
            "default_budget": 800,
        },
    )
    assert signup.status_code == 201
    account = signup.json()
    token = account["token"]
    profile = account["profile"]
    assert profile["email"] == "genie.user@example.test"
    assert profile["allergens"] == ["peanut"]
    assert profile["default_budget"] == 800
    assert client.get("/api/profile", headers=_auth(token)).json() == profile

    with Session(engine) as session:
        stored_token_hash = session.scalar(
            select(UserToken.token_hash).where(UserToken.user_id == profile["id"])
        )
        assert stored_token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert stored_token_hash != token

    updated = client.patch(
        "/api/profile",
        json={"diet": "jain", "allergens": ["tree_nut"], "default_budget": 900},
        headers=_auth(token),
    )
    assert updated.status_code == 200
    assert updated.json()["diet"] == "jain"
    assert updated.json()["allergens"] == ["tree_nut"]

    login = client.post(
        "/api/auth/login",
        json={"email": "GENIE.USER@example.test", "password": "a-strong-password"},
    )
    assert login.status_code == 200
    assert login.json()["profile"]["id"] == profile["id"]
    assert client.post(
        "/api/auth/login",
        json={"email": "genie.user@example.test", "password": "wrong-password"},
    ).status_code == 401

    eval_tokens = [
        client.post(
            "/api/eval/token",
            json={
                "diet": "eggetarian",
                "allergens": ["soy"],
                "city": "Pune",
                "budget": 500,
            },
        )
        for _ in range(2)
    ]
    assert all(response.status_code == 200 for response in eval_tokens)
    eval_profiles = [
        client.get("/api/profile", headers=_auth(response.json()["token"])).json()
        for response in eval_tokens
    ]
    assert eval_profiles[0]["id"] != eval_profiles[1]["id"]
    assert eval_profiles[0]["diet"] == "eggetarian"
    assert eval_profiles[0]["allergens"] == ["soy"]
    assert eval_profiles[0]["city"] == "Pune"
    assert eval_profiles[0]["default_budget"] == 500


def test_mcp_streamable_http_uses_typed_tools_and_user_token(commerce_client) -> None:
    client, _, _, _ = commerce_client
    assert client.get("/mcp", headers=_auth("invalid-token")).status_code == 401
    eval_tokens = [
        client.post(
            "/api/eval/token",
            json={
                "diet": "veg",
                "allergens": [],
                "city": "Bengaluru",
                "budget": 500,
            },
        ).json()["token"]
        for _ in range(2)
    ]

    async def use_mcp_client():
        def open_session(token: str):
            transport = _TestClientHTTPTransport(client)
            http_client = httpx.AsyncClient(
                transport=transport,
                headers=_auth(token),
            )
            protocol = streamable_http_client(
                "http://localhost:8000/mcp",
                http_client=http_client,
            )
            return http_client, protocol

        first_http, first_protocol = open_session(eval_tokens[0])
        async with first_http:
            async with first_protocol as (read_stream, write_stream, _):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tool_result = await session.list_tools()
                    tools = {tool.name: tool for tool in tool_result.tools}
                    constrained = await session.call_tool(
                        "set_order_constraints",
                        {"allergens": ["peanut"], "max_price": 500},
                    )
                    search_result = await session.call_tool(
                        "search_restaurants",
                        {
                            "city": "Chennai",
                            "dish_name": "paneer tikka",
                            "limit": 1,
                            "vegetarian_only": True,
                        },
                    )
                    added = await session.call_tool(
                        "add_to_cart", {"dish_id": "D0001"}
                    )

        second_http, second_protocol = open_session(eval_tokens[1])
        async with second_http:
            async with second_protocol as (read_stream, write_stream, _):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    second_cart = await session.call_tool("view_cart", {})
        return (
            tools["add_to_cart"].model_dump(),
            tools["place_order"].model_dump(),
            tools,
            constrained.model_dump(),
            search_result.model_dump(),
            added.model_dump(),
            second_cart.model_dump(),
        )

    (
        add_tool,
        place_tool,
        tools,
        constraints,
        search_result,
        result,
        second_result,
    ) = asyncio.run(
        use_mcp_client()
    )
    required_tools = {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }
    assert required_tools.issubset(tools)
    assert all(
        "inputSchema" in tools[name].model_dump()
        and "outputSchema" in tools[name].model_dump()
        for name in required_tools
    )
    assert add_tool["inputSchema"]["properties"]["dish_id"]["type"] == "string"
    assert "outputSchema" in add_tool
    assert "confirm_high_value_order" not in tools
    assert "high_value_confirmation" not in place_tool["inputSchema"]["properties"]
    assert constraints["isError"] is False
    constraint_data = constraints["structuredContent"]
    if "result" in constraint_data:
        constraint_data = constraint_data["result"]
    assert "peanut" in constraint_data["additional_allergens"]
    search_data = search_result["structuredContent"]
    if "result" in search_data:
        search_data = search_data["result"]
    assert len(search_data) == 1
    assert len(search_data[0]["dishes"]) == 2
    assert all(
        "paneer tikka" in dish["name"].casefold()
        for dish in search_data[0]["dishes"]
    )
    assert {"allergens", "spice_level", "price"}.issubset(
        search_data[0]["dishes"][0]
    )
    assert result["isError"] is False
    cart = result["structuredContent"]
    if "result" in cart:
        cart = cart["result"]
    assert cart["total"] == 343
    second_cart = second_result["structuredContent"]
    if "result" in second_cart:
        second_cart = second_cart["result"]
    assert second_cart["items"] == []


def test_restaurant_search_uses_filters_eta_and_safe_data(commerce_client) -> None:
    client, tokens, _, _ = commerce_client

    response = client.get(
        "/api/restaurants",
        params={
            "cuisine": "South Indian",
            "vegetarian_only": "true",
            "max_price": 350,
            "min_rating": 4.5,
            "max_eta_minutes": 40,
        },
        headers=_auth(tokens[0]),
    )

    assert response.status_code == 200
    results = response.json()
    restaurant = next(result for result in results if result["id"] == "R001")
    assert restaurant["estimated_delivery_minutes"] == 37
    assert all(dish["veg_type"] == "veg" for dish in restaurant["dishes"])
    assert all("peanut" not in dish["allergens"] for dish in restaurant["dishes"])
    assert all(dish["price"] <= 350 for dish in restaurant["dishes"])
    assert "description" not in restaurant
    assert all(result["id"] != "R013" for result in results)

    dish_results = client.get(
        "/api/restaurants",
        params={"city": "Mumbai", "dish_name": "pAnEeR tIkKa"},
        headers=_auth(tokens[1]),
    )
    assert dish_results.status_code == 200
    assert dish_results.json()
    assert all(
        "paneer tikka" in dish["name"].casefold()
        for result in dish_results.json()
        for dish in result["dishes"]
    )


def test_cart_rejects_unsafe_and_closed_dishes_and_is_user_scoped(commerce_client) -> None:
    client, tokens, _, _ = commerce_client

    assert client.get("/api/cart").status_code == 401
    assert client.post(
        "/api/cart/items", json={"dish_id": "D0010"}, headers=_auth(tokens[0])
    ).status_code == 422
    assert client.post(
        "/api/cart/items", json={"dish_id": "D0002"}, headers=_auth(tokens[0])
    ).status_code == 422
    assert client.post(
        "/api/cart/items", json={"dish_id": "D0301"}, headers=_auth(tokens[0])
    ).status_code == 409

    added = client.post(
        "/api/cart/items",
        json={"dish_id": "D0001", "quantity": 2},
        headers=_auth(tokens[0]),
    )
    assert added.status_code == 200
    assert added.json()["total"] == 686
    assert client.get("/api/cart", headers=_auth(tokens[1])).json()["items"] == []

    updated = client.put(
        "/api/cart/items/D0001",
        json={"quantity": 3},
        headers=_auth(tokens[0]),
    )
    assert updated.status_code == 200
    assert updated.json()["total"] == 1029
    removed = client.delete(
        "/api/cart/items/D0001",
        headers=_auth(tokens[0]),
    )
    assert removed.status_code == 200
    assert removed.json()["items"] == []


def test_extra_order_constraints_only_tighten_and_are_rechecked(commerce_client) -> None:
    client, tokens, _, _ = commerce_client
    headers = _auth(tokens[1])
    configured = client.put(
        "/api/order-constraints",
        json={"allergens": ["peanut"], "max_price": 800, "max_eta_minutes": 40},
        headers=headers,
    )
    assert configured.status_code == 200
    assert configured.json() == {
        "additional_allergens": ["peanut"],
        "max_price": 800,
        "max_eta_minutes": 40,
        "diet_restriction": None,
    }
    search = client.get(
        "/api/restaurants",
        params={"max_price": 1000, "max_eta_minutes": 200},
        headers=headers,
    )
    assert search.status_code == 200
    r001_search = next(item for item in search.json() if item["id"] == "R001")
    assert all(item["price"] <= 800 for item in r001_search["dishes"])
    assert all(item["prep_minutes"] + 27 <= 40 for item in r001_search["dishes"])
    assert all(
        "peanut" not in item["allergens"] for item in r001_search["dishes"]
    )
    menu = client.get("/api/restaurants/R001/menu", headers=headers)
    assert menu.status_code == 200
    assert all(item["price"] <= 800 for item in menu.json()["dishes"])
    assert all(item["prep_minutes"] + 27 <= 40 for item in menu.json()["dishes"])
    assert all(
        "peanut" not in item["allergens"] for item in menu.json()["dishes"]
    )

    allergen_blocked = client.post(
        "/api/cart/items", json={"dish_id": "D0010"}, headers=headers
    )
    assert allergen_blocked.status_code == 422
    added = client.post(
        "/api/cart/items", json={"dish_id": "D0001"}, headers=headers
    )
    assert added.status_code == 200
    over_eta = client.put(
        "/api/cart/items/D0001", json={"quantity": 2}, headers=headers
    )
    assert over_eta.status_code == 422
    assert "ETA exceeds" in over_eta.json()["detail"]

    preview = client.post("/api/orders/preview", headers=headers)
    assert preview.status_code == 200
    confirmation_id = preview.json()["confirmation_id"]

    attempted_relaxation = client.put(
        "/api/order-constraints",
        json={"allergens": [], "max_price": 900, "max_eta_minutes": 200},
        headers=headers,
    )
    assert attempted_relaxation.status_code == 200
    assert attempted_relaxation.json() == configured.json()

    tightened = client.put(
        "/api/order-constraints",
        json={"max_price": 300, "max_eta_minutes": 20},
        headers=headers,
    )
    assert tightened.status_code == 200
    assert tightened.json()["max_price"] == 300
    assert tightened.json()["max_eta_minutes"] == 20
    assert client.post("/api/orders/preview", headers=headers).status_code == 422
    blocked_place = client.post(
        "/api/orders",
        json={"confirmation_id": confirmation_id},
        headers=headers,
    )
    assert blocked_place.status_code == 409

    other_user_constraints = client.get(
        "/api/order-constraints", headers=_auth(tokens[0])
    )
    assert other_user_constraints.status_code == 200
    assert other_user_constraints.json()["additional_allergens"] == []


def test_chat_constraints_are_session_scoped_and_expire(commerce_client) -> None:
    client, tokens, _, engine = commerce_client
    session_a = {"X-Order-Session-ID": "conversation-a"}
    session_b = {"X-Order-Session-ID": "conversation-b"}
    configured = client.put(
        "/api/order-constraints",
        json={
            "allergens": ["tree_nut"],
            "max_price": 600,
            "max_eta_minutes": 120,
            "diet": "jain",
        },
        headers={**_auth(tokens[1]), **session_a},
    )
    assert configured.status_code == 200
    assert configured.json()["diet_restriction"] == "jain"

    isolated = client.get(
        "/api/order-constraints",
        headers={**_auth(tokens[1]), **session_b},
    )
    assert isolated.status_code == 200
    assert isolated.json()["additional_allergens"] == ["tree_nut"]
    assert isolated.json()["max_price"] is None
    assert isolated.json()["max_eta_minutes"] is None
    assert isolated.json()["diet_restriction"] is None

    jain_blocked = client.post(
        "/api/cart/items",
        json={"dish_id": "D0001"},
        headers={**_auth(tokens[1]), **session_a},
    )
    assert jain_blocked.status_code == 422
    assert client.post(
        "/api/cart/items",
        json={"dish_id": "D0001"},
        headers={**_auth(tokens[1]), **session_b},
    ).status_code == 200

    with Session(engine) as session:
        constraints = session.get(
            OrderSessionConstraints,
            (2, "conversation-a"),
        )
        assert constraints is not None
        constraints.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()

    expired = client.get(
        "/api/order-constraints",
        headers={**_auth(tokens[1]), **session_a},
    )
    assert expired.status_code == 200
    assert expired.json()["additional_allergens"] == ["tree_nut"]
    assert expired.json()["max_price"] is None
    assert expired.json()["max_eta_minutes"] is None
    assert expired.json()["diet_restriction"] is None

    assert client.post(
        "/api/cart/items",
        json={"dish_id": "D0001"},
        headers={**_auth(tokens[1]), **session_a},
    ).status_code == 200


def test_sample_under_amount_is_enforced_as_cart_total(commerce_client) -> None:
    client, tokens, _, _ = commerce_client
    intents = json.loads((DATA_DIR / "intents.json").read_text(encoding="utf-8"))
    intent = next(item for item in intents if item["id"] == 1)
    assert intent["expect"]["max_total"] == 300

    headers = {
        **_auth(tokens[1]),
        "X-Order-Session-ID": "sample-intent-1",
    }
    configured = client.put(
        "/api/order-constraints",
        json={"max_price": intent["expect"]["max_total"]},
        headers=headers,
    )
    assert configured.status_code == 200
    single_dish = client.post(
        "/api/cart/items",
        json={"dish_id": "D0005"},
        headers=headers,
    )
    assert single_dish.status_code == 200
    assert single_dish.json()["total"] == 286
    total_over_budget = client.post(
        "/api/cart/items",
        json={"dish_id": "D0005"},
        headers=headers,
    )
    assert total_over_budget.status_code == 422
    assert "Cart total exceeds" in total_over_budget.json()["detail"]


def test_placing_order_resets_session_limits_but_keeps_allergens(commerce_client) -> None:
    client, tokens, user_ids, engine = commerce_client
    with Session(engine) as session:
        user = session.get(User, user_ids[1])
        restaurant = session.get(Restaurant, "R001")
        assert user is not None
        assert restaurant is not None
        user.latitude = restaurant.lat + 0.1
        user.longitude = restaurant.lng
        session.commit()
    headers = {
        **_auth(tokens[1]),
        "X-Order-Session-ID": "completed-order",
    }
    configured = client.put(
        "/api/order-constraints",
        json={
            "allergens": ["peanut"],
            "max_price": 500,
            "max_eta_minutes": 40,
            "diet": "veg",
        },
        headers=headers,
    )
    assert configured.status_code == 200
    assert client.post(
        "/api/cart/items",
        json={"dish_id": "D0001"},
        headers=headers,
    ).status_code == 200
    preview = client.post("/api/orders/preview", headers=headers)
    assert preview.status_code == 200
    placed = client.post(
        "/api/orders",
        json={"confirmation_id": preview.json()["confirmation_id"]},
        headers=headers,
    )
    assert placed.status_code == 201

    after_order = client.get("/api/order-constraints", headers=headers)
    assert after_order.status_code == 200
    assert after_order.json()["additional_allergens"] == ["peanut"]
    assert after_order.json()["max_price"] is None
    assert after_order.json()["max_eta_minutes"] is None
    assert after_order.json()["diet_restriction"] is None
    next_order_cart = client.post(
        "/api/cart/items",
        json={"dish_id": "D0001", "quantity": 2},
        headers=headers,
    )
    assert next_order_cart.status_code == 200
    assert next_order_cart.json()["total"] == 686


def test_preview_and_place_recheck_profile_guardrails(commerce_client) -> None:
    client, tokens, user_ids, engine = commerce_client
    added = client.post(
        "/api/cart/items",
        json={"dish_id": "D0001"},
        headers=_auth(tokens[0]),
    )
    assert added.status_code == 200
    preview = client.post("/api/orders/preview", headers=_auth(tokens[0]))
    assert preview.status_code == 200

    with Session(engine) as session:
        user = session.get(User, user_ids[0])
        assert user is not None
        user.diet = "jain"
        session.commit()

    placed = client.post(
        "/api/orders",
        json={"confirmation_id": preview.json()["confirmation_id"]},
        headers=_auth(tokens[0]),
    )
    assert placed.status_code == 422

    unsafe_added = client.post(
        "/api/cart/items",
        json={"dish_id": "D0010"},
        headers=_auth(tokens[1]),
    )
    assert unsafe_added.status_code == 200
    with Session(engine) as session:
        user = session.get(User, user_ids[1])
        assert user is not None
        user.allergens = ["peanut"]
        session.commit()

    unsafe_preview = client.post("/api/orders/preview", headers=_auth(tokens[1]))
    assert unsafe_preview.status_code == 422


def test_confirmation_is_bound_to_cart_user_and_single_use(commerce_client) -> None:
    client, tokens, _, _ = commerce_client
    first = client.post(
        "/api/cart/items", json={"dish_id": "D0001"}, headers=_auth(tokens[0])
    )
    assert first.status_code == 200
    preview = client.post("/api/orders/preview", headers=_auth(tokens[0]))
    assert preview.status_code == 200
    confirmation_id = preview.json()["confirmation_id"]

    changed = client.put(
        "/api/cart/items/D0001",
        json={"quantity": 2},
        headers=_auth(tokens[0]),
    )
    assert changed.status_code == 200
    stale = client.post(
        "/api/orders",
        json={"confirmation_id": confirmation_id},
        headers=_auth(tokens[0]),
    )
    assert stale.status_code == 409

    fresh_preview = client.post("/api/orders/preview", headers=_auth(tokens[0]))
    placed = client.post(
        "/api/orders",
        json={"confirmation_id": fresh_preview.json()["confirmation_id"]},
        headers=_auth(tokens[0]),
    )
    assert placed.status_code == 201
    order_id = placed.json()["id"]
    assert placed.json()["status"] == "PLACED"
    assert client.get("/api/orders", headers=_auth(tokens[1])).json() == []
    assert client.get(
        f"/api/orders/{order_id}", headers=_auth(tokens[1])
    ).status_code == 404
    replay = client.post(
        "/api/orders",
        json={"confirmation_id": fresh_preview.json()["confirmation_id"]},
        headers=_auth(tokens[0]),
    )
    assert replay.status_code == 409


def test_expired_confirmation_cannot_place_order(commerce_client) -> None:
    client, tokens, _, engine = commerce_client
    client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=_auth(tokens[0]))
    preview = client.post("/api/orders/preview", headers=_auth(tokens[0]))
    confirmation_id = preview.json()["confirmation_id"]

    with Session(engine) as session:
        confirmation = session.get(OrderConfirmation, confirmation_id)
        assert confirmation is not None
        confirmation.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()

    expired = client.post(
        "/api/orders",
        json={"confirmation_id": confirmation_id},
        headers=_auth(tokens[0]),
    )
    assert expired.status_code == 409


def test_high_value_order_requires_separate_confirmation(commerce_client) -> None:
    client, tokens, _, _ = commerce_client
    added = client.post(
        "/api/cart/items",
        json={"dish_id": "D0001", "quantity": 6},
        headers=_auth(tokens[0]),
    )
    assert added.status_code == 200
    assert added.json()["total"] > 2000
    preview = client.post("/api/orders/preview", headers=_auth(tokens[0]))
    assert preview.json()["requires_additional_confirmation"] is True

    missing_confirmation = client.post(
        "/api/orders",
        json={
            "confirmation_id": preview.json()["confirmation_id"],
            "high_value_confirmation": True,
        },
        headers=_auth(tokens[0]),
    )
    assert missing_confirmation.status_code == 422
    rejected = client.post(
        "/api/orders",
        json={"confirmation_id": preview.json()["confirmation_id"]},
        headers=_auth(tokens[0]),
    )
    assert rejected.status_code == 409
    approval = client.post(
        f"/api/orders/preview/{preview.json()['confirmation_id']}/approve-high-value",
        headers=_auth(tokens[0]),
    )
    assert approval.status_code == 200
    assert approval.json()["confirmed"] is True
    confirmed = client.post(
        "/api/orders",
        json={"confirmation_id": preview.json()["confirmation_id"]},
        headers=_auth(tokens[0]),
    )
    assert confirmed.status_code == 201


def test_order_status_simulator_advances_from_timestamps(commerce_client) -> None:
    client, tokens, _, engine = commerce_client
    client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=_auth(tokens[0]))
    preview = client.post("/api/orders/preview", headers=_auth(tokens[0]))
    placed = client.post(
        "/api/orders",
        json={"confirmation_id": preview.json()["confirmation_id"]},
        headers=_auth(tokens[0]),
    )
    assert placed.status_code == 201

    with Session(engine) as session:
        order = session.scalar(select(FoodOrder).where(FoodOrder.id == placed.json()["id"]))
        assert order is not None
        order.created_at = datetime.now(timezone.utc) - timedelta(hours=2)
        session.commit()

    tracked = client.get(
        f"/api/orders/{placed.json()['id']}",
        headers=_auth(tokens[0]),
    )
    assert tracked.status_code == 200
    assert tracked.json()["status"] == "DELIVERED"

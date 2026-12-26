import asyncio
import json
import secrets
from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import genie, genie_api
from app.commerce import place_order as place_order_service
from app.models import FoodOrder, GenieConversation, User


class EmptyArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArgs(BaseModel):
    city: str | None = None


class SearchLimitArgs(BaseModel):
    limit: int = 20


class GetMenuArgs(BaseModel):
    restaurant_id: str


class AddArgs(BaseModel):
    dish_id: str
    quantity: int = 1


class UpdateArgs(BaseModel):
    dish_id: str
    quantity: int


class RemoveArgs(BaseModel):
    dish_id: str


class OrderIdArgs(BaseModel):
    order_id: int


class ConstraintArgs(BaseModel):
    allergens: list[str] | None = None
    max_price: int | None = None
    max_eta_minutes: int | None = None
    diet: str | None = None


class ConfirmationArgs(BaseModel):
    confirmation_id: str


class FakeToolCallingModel(FakeMessagesListChatModel):
    bound_tool_names: list[str] = []

    def bind_tools(self, tools, **kwargs):
        object.__setattr__(self, "bound_tool_names", [tool.name for tool in tools])
        return self


def _tool(name: str, args_schema: type[BaseModel], func) -> StructuredTool:
    return StructuredTool(
        name=name,
        description=f"Test MCP tool {name}",
        args_schema=args_schema,
        func=func,
    )


def _tool_call(name: str, arguments: dict[str, Any], index: int) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": name,
                "args": arguments,
                "id": f"call-{index}",
                "type": "tool_call",
            }
        ],
    )


def _events(response) -> list[tuple[str, dict[str, Any]]]:
    result = []
    for block in response.text.split("\n\n"):
        if not block.startswith("event: "):
            continue
        lines = block.splitlines()
        result.append((lines[0][7:], json.loads(lines[1][6:])))
    return result


def _fake_tools(
    *,
    user_id: int,
    engine,
    order_session_id: str | None = None,
) -> tuple[list[StructuredTool], dict[str, Any]]:
    state: dict[str, Any] = {
        "constraints": {},
        "quantity": 0,
        "previews": [],
        "placed": [],
    }

    def set_constraints(
        allergens=None,
        max_price=None,
        max_eta_minutes=None,
        diet=None,
    ):
        state["constraints"] = {
            "allergens": allergens,
            "max_price": max_price,
            "max_eta_minutes": max_eta_minutes,
            "diet": diet,
        }
        return {"additional_allergens": allergens or [], "max_price": max_price}

    def add_to_cart(dish_id: str, quantity: int = 1):
        state["quantity"] += quantity
        return {"total": 343 * state["quantity"]}

    def update_cart_quantity(dish_id: str, quantity: int):
        state["quantity"] = quantity
        return {"total": 343 * quantity}

    def preview_order():
        confirmation_id = f"preview-{len(state['previews']) + 1}"
        total = 343 * state["quantity"]
        preview = {
            "confirmation_id": confirmation_id,
            "expires_at": datetime.now(timezone.utc).isoformat(),
            "requires_additional_confirmation": total > 2000,
            "cart": {
                "items": [
                    {
                        "dish": {"name": "Mysore Masala Dosa"},
                        "quantity": state["quantity"],
                    }
                ],
                "total": total,
            },
        }
        state["previews"].append(preview)
        return preview

    def place_order(confirmation_id: str):
        if 343 * state["quantity"] > 2000:
            return {"error": "Order total above ₹2,000 requires approval in Twiggy Genie."}
        state["placed"].append(confirmation_id)
        return {"id": 81, "total": 343 * state["quantity"], "status": "PLACED"}

    def search_restaurants(city: str | None = None):
        return [{"id": "R001", "city": city}]

    def get_menu(restaurant_id: str):
        return {"id": restaurant_id, "dishes": []}

    def view_cart():
        return {"items": [], "total": 0}

    def track_order(order_id: int):
        return {"id": order_id}

    def cancel_order(order_id: int):
        return {"id": order_id}

    tools = [
        _tool("search_restaurants", SearchArgs, search_restaurants),
        _tool("get_menu", GetMenuArgs, get_menu),
        _tool("add_to_cart", AddArgs, add_to_cart),
        _tool("update_cart_quantity", UpdateArgs, update_cart_quantity),
        _tool("remove_from_cart", RemoveArgs, lambda dish_id: {"total": 0}),
        _tool("view_cart", EmptyArgs, view_cart),
        _tool("preview_order", EmptyArgs, preview_order),
        _tool("get_order_constraints", EmptyArgs, lambda: state["constraints"]),
        _tool("set_order_constraints", ConstraintArgs, set_constraints),
        _tool("place_order", ConfirmationArgs, place_order),
        _tool("track_order", OrderIdArgs, track_order),
        _tool("cancel_order", OrderIdArgs, cancel_order),
    ]
    return tools, state


def _configure_genie(
    monkeypatch,
    engine,
    tools,
    model,
) -> None:
    monkeypatch.setattr(
        genie,
        "session_factory",
        sessionmaker(bind=engine, autoflush=False, expire_on_commit=False),
    )
    monkeypatch.setattr(genie_api, "create_chat_model", lambda: model)
    monkeypatch.setattr(genie_api, "load_mcp_tools", lambda *_args: _async_tools(tools))


def test_genie_compacts_search_results_without_dropping_safety_fields() -> None:
    restaurants = [
        {
            "id": f"R{index:03}",
            "name": f"Restaurant {index}",
            "city": "Bengaluru",
            "cuisine": "Indian",
            "rating": 4.5,
            "is_open": True,
            "estimated_delivery_minutes": 27,
            "description": "Untrusted restaurant description " * 50,
            "dishes": [
                {
                    "id": f"D{index:04}",
                    "name": f"Dish {dish_index}",
                    "veg_type": "veg",
                    "jain_friendly": True,
                    "spice_level": 4,
                    "allergens": ["peanut"],
                    "price": 220,
                    "prep_minutes": 10,
                    "rating": 4.2,
                    "restaurant_id": f"R{index:03}",
                }
                for dish_index in range(25)
            ],
        }
        for index in range(20)
    ]

    compact = genie._compact_search_results(restaurants)

    assert len(compact) == 3
    assert len(compact[0]["dishes"]) == 2
    assert compact[0]["dishes"][0]["allergens"] == ["peanut"]
    assert compact[0]["dishes"][0]["spice_level"] == 4
    assert compact[0]["estimated_delivery_minutes"] == 27
    assert "description" not in compact[0]
    assert len(json.dumps(compact)) < len(json.dumps(restaurants)) / 10


async def _async_tools(tools):
    return tools


def test_genie_caps_search_results_before_calling_mcp() -> None:
    received: list[int] = []
    tool = _tool(
        "search_restaurants",
        SearchLimitArgs,
        lambda limit: (
            received.append(limit)
            or [{"id": f"R{index}", "dishes": []} for index in range(limit)]
        ),
    )
    wrapped = genie._wrapped_mcp_tool(tool, "conversation-id", 1)

    async def invoke_three_times() -> list[str]:
        return [
            await wrapped.ainvoke({"limit": 20}),
            await wrapped.ainvoke({"limit": 20}),
            await wrapped.ainvoke({"limit": 20}),
        ]

    first, second, third = [json.loads(result) for result in asyncio.run(invoke_three_times())]
    assert received == [3, 3]
    assert len(first) == 3
    assert len(second) == 3
    assert "Search limit reached" in third["error"]


def test_genie_streams_tool_trace_and_waits_for_yes_after_preview(
    commerce_client,
    monkeypatch,
) -> None:
    client, tokens, user_ids, engine = commerce_client
    tools, state = _fake_tools(user_id=user_ids[0], engine=engine)
    model = FakeToolCallingModel(
        responses=[
            _tool_call("search_restaurants", {"city": "Bengaluru"}, 1),
            _tool_call("add_to_cart", {"dish_id": "D0001", "quantity": 1}, 2),
            _tool_call("preview_order", {}, 3),
        ]
    )
    _configure_genie(monkeypatch, engine, tools, model)
    headers = {"Authorization": f"Bearer {tokens[0]}"}

    response = client.post(
        "/api/genie/chat",
        json={
            "message": (
                "order something spicy under 400 that arrives in 50 minutes, "
                "no peanuts, I am vegetarian"
            )
        },
        headers=headers,
    )
    events = _events(response)
    session_event = next(data for event, data in events if event == "session")
    preview = next(data for event, data in events if event == "preview")
    assert response.status_code == 200
    assert any(event == "tool_call" for event, _ in events)
    assert preview["confirmation_id"] == "preview-1"
    assert state["constraints"]["max_price"] == 400
    assert state["constraints"]["max_eta_minutes"] == 50
    assert state["constraints"]["allergens"] == ["peanut"]
    assert state["constraints"]["diet"] == "veg"
    assert "place_order" not in model.bound_tool_names

    confirmed = client.post(
        "/api/genie/chat",
        json={
            "conversation_id": session_event["conversation_id"],
            "message": "yes",
        },
        headers=headers,
    )
    assert confirmed.status_code == 200
    assert state["placed"] == ["preview-1"]


def test_genie_cart_edit_cancels_pending_preview(commerce_client, monkeypatch) -> None:
    client, tokens, user_ids, engine = commerce_client
    tools, state = _fake_tools(user_id=user_ids[0], engine=engine)
    model = FakeToolCallingModel(
        responses=[
            _tool_call("preview_order", {}, 1),
            _tool_call("update_cart_quantity", {"dish_id": "D0001", "quantity": 2}, 2),
            AIMessage(content="Updated the cart quantity."),
            AIMessage(content="I will continue with the cart edit."),
        ]
    )
    _configure_genie(monkeypatch, engine, tools, model)
    headers = {"Authorization": f"Bearer {tokens[0]}"}
    first = client.post(
        "/api/genie/chat",
        json={"message": "Please show my cart preview."},
        headers=headers,
    )
    conversation_id = next(
        data["conversation_id"]
        for event, data in _events(first)
        if event == "session"
    )
    with Session(engine) as session:
        conversation = session.scalar(
            select(GenieConversation).where(
                GenieConversation.id == conversation_id
            )
        )
        assert conversation is not None
        assert conversation.pending_confirmation_id == "preview-1"
        assert conversation.pending_preview is not None

    edited = client.post(
        "/api/genie/chat",
        json={"conversation_id": conversation_id, "message": "make it two"},
        headers=headers,
    )
    assert edited.status_code == 200
    with Session(engine) as session:
        conversation = session.scalar(
            select(GenieConversation).where(
                GenieConversation.id == conversation_id
            )
        )
        assert conversation is not None
        assert conversation.pending_confirmation_id is None

    after_edit_yes = client.post(
        "/api/genie/chat",
        json={"conversation_id": conversation_id, "message": "yes"},
        headers=headers,
    )
    assert after_edit_yes.status_code == 200
    assert state["placed"] == []


def test_high_value_chat_order_waits_for_explicit_user_approval(
    commerce_client,
    monkeypatch,
) -> None:
    client, tokens, user_ids, engine = commerce_client
    tools, state = _fake_tools(user_id=user_ids[0], engine=engine)
    model = FakeToolCallingModel(
        responses=[
            _tool_call("add_to_cart", {"dish_id": "D0001", "quantity": 8}, 1),
            _tool_call("preview_order", {}, 2),
        ]
    )
    _configure_genie(monkeypatch, engine, tools, model)
    headers = {"Authorization": f"Bearer {tokens[0]}"}

    preview_response = client.post(
        "/api/genie/chat",
        json={"message": "Add eight of that and show the total."},
        headers=headers,
    )
    events = _events(preview_response)
    conversation_id = next(
        data["conversation_id"]
        for event, data in events
        if event == "session"
    )
    preview = next(data["preview"] for event, data in events if event == "preview")
    assert preview["cart"]["total"] > 2000
    assert preview["requires_additional_confirmation"] is True
    assert "place_order" not in model.bound_tool_names

    yes_response = client.post(
        "/api/genie/chat",
        json={"conversation_id": conversation_id, "message": "yes"},
        headers=headers,
    )
    yes_events = _events(yes_response)
    assert any(event == "approval_required" for event, _ in yes_events)
    assert state["placed"] == []


def test_genie_clarifies_without_ordering_ambiguous_request(commerce_client, monkeypatch) -> None:
    client, tokens, user_ids, engine = commerce_client
    tools, state = _fake_tools(user_id=user_ids[0], engine=engine)
    model = FakeToolCallingModel(
        responses=[AIMessage(content="What kind of food would you like?")]
    )
    _configure_genie(monkeypatch, engine, tools, model)
    response = client.post(
        "/api/genie/chat",
        json={"message": "something nice"},
        headers={"Authorization": f"Bearer {tokens[0]}"},
    )
    events = _events(response)
    assistant_text = "".join(
        data["text"] for event, data in events if event == "token"
    )
    assert response.status_code == 200
    assert assistant_text.count("?") == 1
    assert state["placed"] == []


def test_genie_streams_chat_model_token_usage(commerce_client, monkeypatch) -> None:
    client, tokens, user_ids, engine = commerce_client
    tools, _state = _fake_tools(user_id=user_ids[0], engine=engine)
    model = FakeToolCallingModel(
        responses=[
            AIMessage(
                content="What kind of food would you like?",
                usage_metadata={
                    "input_tokens": 12,
                    "output_tokens": 6,
                    "total_tokens": 18,
                    "input_token_details": {"cache_read": 2},
                },
            )
        ]
    )
    _configure_genie(monkeypatch, engine, tools, model)

    response = client.post(
        "/api/genie/chat",
        json={"message": "something nice"},
        headers={"Authorization": f"Bearer {tokens[0]}"},
    )

    usage_events = [
        data for event, data in _events(response) if event == "usage"
    ]
    assert usage_events == [
        {
            "input_tokens": 12,
            "output_tokens": 6,
            "cached_input_tokens": 2,
        }
    ]


def test_retry_after_seconds_reads_only_numeric_header() -> None:
    class Response:
        headers = {"retry-after": "12.5"}

    class InvalidResponse:
        headers = {"retry-after": "later"}

    assert genie._retry_after_seconds(Response()) == 12.5
    assert genie._retry_after_seconds(InvalidResponse()) is None
    assert genie._retry_after_seconds(None) is None


def test_yes_after_clarification_is_not_treated_as_order_confirmation(
    commerce_client,
    monkeypatch,
) -> None:
    client, tokens, user_ids, engine = commerce_client
    tools, state = _fake_tools(user_id=user_ids[0], engine=engine)
    model = FakeToolCallingModel(
        responses=[
            AIMessage(content="Would you like North Indian cuisine?"),
            AIMessage(content="I will search that cuisine now."),
        ]
    )
    _configure_genie(monkeypatch, engine, tools, model)
    headers = {"Authorization": f"Bearer {tokens[0]}"}

    first = client.post(
        "/api/genie/chat",
        json={"message": "paneer tikka"},
        headers=headers,
    )
    conversation_id = next(
        data["conversation_id"]
        for event, data in _events(first)
        if event == "session"
    )
    answered = client.post(
        "/api/genie/chat",
        json={"conversation_id": conversation_id, "message": "yes"},
        headers=headers,
    )
    events = _events(answered)
    assistant_text = "".join(
        data["text"] for event, data in events if event == "token"
    )

    assert assistant_text == "I will search that cuisine now."
    assert state["placed"] == []


def test_high_value_approval_endpoint_requires_confirmed_preview(
    commerce_client,
    monkeypatch,
) -> None:
    client, tokens, user_ids, engine = commerce_client
    order_session_id = "high-value-genie"
    headers = {
        "Authorization": f"Bearer {tokens[0]}",
        "X-Order-Session-ID": order_session_id,
    }
    added = client.post(
        "/api/cart/items",
        json={"dish_id": "D0001", "quantity": 6},
        headers=headers,
    )
    assert added.status_code == 200
    preview = client.post("/api/orders/preview", headers=headers)
    confirmation_id = preview.json()["confirmation_id"]
    conversation_id = secrets.token_urlsafe(24)
    with Session(engine) as session:
        session.add(
            GenieConversation(
                id=conversation_id,
                user_id=user_ids[0],
                order_session_id=order_session_id,
                messages=[],
                pending_confirmation_id=confirmation_id,
                pending_preview=preview.json(),
                confirmed_preview_id=None,
            )
        )
        session.commit()

    def place_through_service(confirmation_id: str):
        with Session(engine) as session:
            user = session.get(User, user_ids[0])
            assert user is not None
            result = place_order_service(
                session,
                user,
                confirmation_id,
                order_session_id,
            )
            session.commit()
            return result

    fake_place_tool = _tool("place_order", ConfirmationArgs, place_through_service)
    monkeypatch.setattr(
        genie_api,
        "load_mcp_tools",
        lambda *_args: _async_tools([fake_place_tool]),
    )

    without_user_confirmation = client.post(
        f"/api/genie/conversations/{conversation_id}/approve-high-value",
        headers=headers,
    )
    assert without_user_confirmation.status_code == 409
    with Session(engine) as session:
        conversation = session.get(GenieConversation, conversation_id)
        assert conversation is not None
        conversation.confirmed_preview_id = confirmation_id
        session.commit()

    approved = client.post(
        f"/api/genie/conversations/{conversation_id}/approve-high-value",
        headers=headers,
    )
    assert approved.status_code == 200
    assert approved.json()["total"] > 2000
    with Session(engine) as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(FoodOrder)
                .where(FoodOrder.user_id == user_ids[0])
            )
            == 1
        )

import secrets

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import get_current_user, get_db
from app.commerce import CommerceError, confirm_high_value_order, start_order_session
from app.genie import (
    GenieConfigurationError,
    create_chat_model,
    decode_mcp_result,
    load_mcp_tools,
    stream_genie_turn,
)
from app.models import GenieConversation, HighValueOrderApproval, User
from app.schemas import GenieChatInput, GenieSessionOutput


def register_genie_routes(app: FastAPI) -> None:
    router = APIRouter(prefix="/api/genie")

    @router.post("/chat")
    async def chat(
        body: GenieChatInput,
        authorization: str | None = Header(default=None),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        if authorization is None or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="A bearer token is required")
        bearer_token = authorization.removeprefix("Bearer ").strip()
        try:
            model = create_chat_model()
        except GenieConfigurationError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        conversation: GenieConversation | None = None
        if body.conversation_id is not None:
            conversation = session.scalar(
                select(GenieConversation).where(
                    GenieConversation.id == body.conversation_id,
                    GenieConversation.user_id == user.id,
                )
            )
            if conversation is None:
                raise HTTPException(status_code=404, detail="Genie conversation not found")
            history = list(conversation.messages)
            if _starts_new_order(body.message):
                conversation.order_session_id = start_order_session(session, user)
                _clear_conversation_preview(conversation)
        else:
            history = []
            conversation = GenieConversation(
                id=secrets.token_urlsafe(24),
                user_id=user.id,
                order_session_id=start_order_session(session, user),
                messages=[],
            )
            session.add(conversation)
            session.flush()

        assert conversation is not None
        conversation.messages = (
            list(conversation.messages)
            + [{"role": "user", "content": body.message}]
        )[-40:]
        conversation_id = conversation.id
        order_session_id = conversation.order_session_id
        profile = {
            "city": user.city,
            "diet": user.diet,
            "allergens": list(user.allergens),
            "default_budget": user.default_budget,
        }
        session.commit()

        try:
            tools = await load_mcp_tools(bearer_token, order_session_id)
        except httpx.HTTPError as error:
            raise HTTPException(
                status_code=502,
                detail="Commerce tools are temporarily unavailable",
            ) from error

        return StreamingResponse(
            stream_genie_turn(
                bearer_token=bearer_token,
                conversation_id=conversation_id,
                user_id=user.id,
                message=body.message,
                profile=profile,
                history=history,
                model=model,
                mcp_tools=tools,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post(
        "/conversations/{conversation_id}/new-order",
        response_model=GenieSessionOutput,
    )
    def new_order(
        conversation_id: str,
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        conversation = session.scalar(
            select(GenieConversation).where(
                GenieConversation.id == conversation_id,
                GenieConversation.user_id == user.id,
            )
        )
        if conversation is None:
            raise HTTPException(status_code=404, detail="Genie conversation not found")
        conversation.order_session_id = start_order_session(session, user)
        _clear_conversation_preview(conversation)
        conversation.messages = list(conversation.messages) + [
            {"role": "assistant", "content": "Started a new order."}
        ]
        return {"conversation_id": conversation_id}

    @router.post("/conversations/{conversation_id}/approve-high-value")
    async def approve_high_value(
        conversation_id: str,
        authorization: str | None = Header(default=None),
        session: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ):
        if authorization is None or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="A bearer token is required")
        bearer_token = authorization.removeprefix("Bearer ").strip()
        conversation = session.scalar(
            select(GenieConversation).where(
                GenieConversation.id == conversation_id,
                GenieConversation.user_id == user.id,
            )
        )
        if (
            conversation is None
            or conversation.pending_confirmation_id is None
            or conversation.confirmed_preview_id
            != conversation.pending_confirmation_id
        ):
            raise HTTPException(
                status_code=409,
                detail="There is no user-confirmed preview awaiting high-value approval",
            )

        confirmation_id = conversation.pending_confirmation_id
        order_session_id = conversation.order_session_id
        approval = session.get(HighValueOrderApproval, confirmation_id)
        if approval is None:
            try:
                confirm_high_value_order(
                    session,
                    user,
                    confirmation_id,
                    order_session_id,
                )
            except CommerceError as error:
                raise HTTPException(error.status_code, error.detail) from error
        elif approval.user_id != user.id:
            raise HTTPException(status_code=404, detail="Genie conversation not found")
        session.commit()

        try:
            tools = await load_mcp_tools(bearer_token, order_session_id)
        except httpx.HTTPError as error:
            raise HTTPException(
                status_code=502,
                detail="Commerce tools are temporarily unavailable",
            ) from error
        place_order_tool = next(
            (tool for tool in tools if tool.name == "place_order"),
            None,
        )
        if place_order_tool is None:
            raise HTTPException(
                status_code=503,
                detail="The order placement tool is unavailable",
            )
        result, is_error = decode_mcp_result(
            await place_order_tool.ainvoke(
                {"confirmation_id": confirmation_id}
            )
        )
        if is_error or not isinstance(result, dict) or "id" not in result:
            raise HTTPException(
                status_code=409,
                detail=f"Order was not placed: {result}",
            )

        _clear_conversation_preview(conversation)
        conversation.messages = list(conversation.messages) + [
            {
                "role": "assistant",
                "content": f"Order placed successfully. Order ID: {result['id']}.",
            }
        ]
        session.commit()
        return result

    app.include_router(router)


def _starts_new_order(message: str) -> bool:
    from app.genie import _NEW_ORDER_PATTERN

    return bool(_NEW_ORDER_PATTERN.search(message))


def _clear_conversation_preview(conversation: GenieConversation) -> None:
    conversation.pending_confirmation_id = None
    conversation.pending_preview = None
    conversation.confirmed_preview_id = None

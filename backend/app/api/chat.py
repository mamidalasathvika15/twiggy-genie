import logging
import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..agent import genie
from ..config import settings
from ..db import get_db, session_scope, utcnow
from ..models import Conversation, Profile
from .deps import RateLimit, current_profile

log = logging.getLogger("twiggy.chat")
router = APIRouter(prefix="/api/chat", tags=["genie"])


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


def _latest(db: Session, user_id: int) -> Conversation:
    stmt = select(Conversation).where(Conversation.user_id == user_id).order_by(Conversation.updated_at.desc())
    row = db.scalars(stmt.limit(1)).first()
    if not row:
        row = Conversation(id=secrets.token_hex(16), user_id=user_id, messages=[], state={})
        db.add(row)
        db.flush()
    return row


@router.get("")
def conversation(profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> dict:
    return {
        "messages": _latest(db, profile.user_id).messages,
        "ideas": genie.meal_ideas(),
        "engine": settings.llm_model if settings.llm_enabled else "basic mode",
    }


@router.delete("", status_code=204)
def reset(profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> None:
    db.add(Conversation(id=secrets.token_hex(16), user_id=profile.user_id, messages=[], state={}))


@router.post("", dependencies=[Depends(RateLimit(60, 60))])
async def send(body: MessageIn, request: Request) -> StreamingResponse:
    """Server-sent events: text, tool_start, tool_end, cart, preview, reconfirm, order, notice, done."""

    def load() -> tuple[int, str, list, dict]:
        with session_scope() as db:
            user_id = current_profile(request, db).user_id
            row = _latest(db, user_id)
            state = dict(row.state)
            # Withdraw any preview now. If this request dies halfway, an old "yes" must not still be waiting.
            row.state = {**state, "pending": None}
            return user_id, row.id, list(row.messages), state

    def save(conversation_id: str, messages: list, state: dict) -> None:
        with session_scope() as db:
            row = db.get(Conversation, conversation_id)
            row.messages, row.state, row.updated_at = messages[-60:], state, utcnow()

    user_id, conversation_id, messages, state = await run_in_threadpool(load)
    text = body.message.strip()

    async def stream():
        try:
            async for event in genie.run_turn(user_id, text, messages, state):
                if event["type"] == "done":  # save first, so the next message always sees this one
                    reply = {"role": "assistant", "text": event["text"], "trace": event["trace"], "preview": event["preview"], "order": event["order"]}
                    await run_in_threadpool(save, conversation_id, [*messages, {"role": "user", "text": text}, reply], state)
                yield genie.encode(event)
        except Exception:
            log.exception("chat turn failed")
            await run_in_threadpool(save, conversation_id, messages, {**state, "pending": None})
            yield genie.encode({"type": "error", "text": "Something went wrong and nothing was ordered. Please try again."})

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

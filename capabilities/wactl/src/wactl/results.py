"""Capability-owned bounded WhatsApp result models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ResultModel(BaseModel):
    """Strict base for values allowed to cross the capability boundary."""

    model_config = ConfigDict(extra="forbid")


class SessionStatus(ResultModel):
    account: str
    logged_in: bool
    state: Literal["chats", "qr", "unknown"]


class Chat(ResultModel):
    title: str = Field(max_length=200)
    unread: int = Field(ge=0)

    @classmethod
    def from_raw(cls, value: dict[str, object]) -> Chat:
        return cls(title=str(value["title"])[:200], unread=int(value["unread"]))


class ChatList(ResultModel):
    account: str
    total: int = Field(ge=0)
    chats: list[Chat]
    truncated: bool = False
    hint: str | None = None


class Message(ResultModel):
    time: str | None = None
    sender: str | None = Field(default=None, max_length=200)
    text: str = Field(max_length=4000)
    truncated: bool = False

    @classmethod
    def from_raw(cls, value: dict[str, str | None]) -> Message:
        text = value["text"] or "(non-text message)"
        sender = value.get("sender")
        return cls(
            time=value.get("time"),
            sender=sender[:200] if sender else None,
            text=text[:4000],
            truncated=len(text) > 4000,
        )


class MessagePage(ResultModel):
    account: str
    chat: str
    total: int = Field(ge=0)
    messages: list[Message]
    truncated: bool = False
    chat_opened: bool
    notice: str


class NumberCheck(ResultModel):
    account: str
    number: str
    on_whatsapp: bool
    method: Literal["wa.me best-effort"] = "wa.me best-effort"
    chat_opened: bool
    notice: str | None = None


class Account(ResultModel):
    name: str
    label: str | None = None


class AccountsResult(ResultModel):
    accounts: list[Account]

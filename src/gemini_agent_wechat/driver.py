from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Optional

from .bridge import WeChatBridge


@dataclass
class InboundBatchEvent:
    claim_id: str
    from_user_id: str
    context_token: Optional[str]
    recommended_key: str
    messages: list


class AgentDriver(ABC):
    # 抽象驱动接口：当前由 CloudCliDriver 运行在 Gemini PA Remote Computer，
    # 未来 Google 开放消费端 Inbound Webhook / MCP Events 后可直接插接新驱动
    @abstractmethod
    def receive_next(self) -> Optional[InboundBatchEvent]:
        raise NotImplementedError

    @abstractmethod
    def deliver_reply(
        self,
        event: InboundBatchEvent,
        reply_text: str,
        auto_split: bool = True,
    ) -> Dict[str, Any]:
        raise NotImplementedError


class CloudCliDriver(AgentDriver):
    def __init__(self, bridge: WeChatBridge, poll_timeout: int = 42, download_media: bool = True) -> None:
        self.bridge = bridge
        self.poll_timeout = poll_timeout
        self.download_media = download_media

    def receive_next(self) -> Optional[InboundBatchEvent]:
        res, code = self.bridge.pull_and_claim(
            download_media=self.download_media,
            timeout=self.poll_timeout,
        )
        if code != 0 or res.get("status") != "MESSAGES":
            return None
        return InboundBatchEvent(
            claim_id=str(res["claim_id"]),
            from_user_id=str(res["from_user_id"]),
            context_token=res.get("context_token"),
            recommended_key=str(res["recommended_key"]),
            messages=list(res["messages"]),
        )

    def deliver_reply(
        self,
        event: InboundBatchEvent,
        reply_text: str,
        auto_split: bool = True,
    ) -> Dict[str, Any]:
        res, code = self.bridge.send_text(
            to_user_id=event.from_user_id,
            text=reply_text,
            context_token=event.context_token,
            idem_key=event.recommended_key,
            proactive=False,
            auto_split=auto_split,
        )
        if code == 0:
            self.bridge.store.finish_claim(event.claim_id)
            try:
                self.bridge.set_typing(event.from_user_id, "stop")
            except Exception:
                pass
        return res

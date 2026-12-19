import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()

@dataclass
class RuntimeState:
    fyers: Any = None
    data_socket: Any = None
    connected: bool = False
    authenticated: bool = False
    last_tick_at: str | None = None
    last_error: str | None = None
    subscribed_symbols: set[str] = field(default_factory=set)
    quotes: dict[str, dict] = field(default_factory=dict)
    evaluations: dict[str, dict] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    clients: set[Any] = field(default_factory=set)

runtime = RuntimeState()

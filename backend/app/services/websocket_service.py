import json
from typing import Dict, Set

from fastapi import WebSocket


class ConnectionManager:
    def __init__(self):
        # Maps user_id to all of that user's open sockets (one per tab), so
        # every tab receives events and one tab closing never unregisters another.
        self.active_connections: Dict[str, Set[WebSocket]] = {}

    async def connect(self, websocket: WebSocket, user_id: str) -> None:
        await websocket.accept()
        self.active_connections.setdefault(user_id, set()).add(websocket)

    def disconnect(self, user_id: str, websocket: WebSocket) -> None:
        # Remove only this socket, leaving the user's other connections intact.
        sockets = self.active_connections.get(user_id)
        if not sockets:
            return
        sockets.discard(websocket)
        if not sockets:
            del self.active_connections[user_id]

    async def send_to_user(self, user_id: str, message: dict) -> None:
        sockets = self.active_connections.get(user_id)
        if not sockets:
            return
        payload = json.dumps(message)
        # Iterate over a copy: failed sockets are removed while looping.
        for websocket in list(sockets):
            try:
                await websocket.send_text(payload)
            except Exception:
                self.disconnect(user_id, websocket)

    async def send_document_ready(
        self, user_id: str, document_id: str, filename: str
    ) -> None:
        await self.send_to_user(
            user_id=user_id,
            message={
                "event": "document_ready",
                "document_id": document_id,
                "filename": filename,
                "status": "ready",
            },
        )

    async def send_document_failed(
        self, user_id: str, document_id: str, filename: str
    ) -> None:
        await self.send_to_user(
            user_id=user_id,
            message={
                "event": "document_failed",
                "document_id": document_id,
                "filename": filename,
                "status": "failed",
            },
        )


manager = ConnectionManager()

"""The agent's side of a session socket (Agentic Bay protocol, Phase 5).

Opens the `ws_url` from POST /connect (single-use token, no key in the URL),
runs each command as a task so a CANCEL can stop it, tags replies with the
command's `job_id`, reports failures as FAILED (the user's service fee is
refunded), answers disputes once, and reconnects with a signed token request if
the socket drops. Replayed messages (same `seq`) are ignored.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import websockets

from .agentic_protocol import (
    SeqTracker,
    cancel_ack,
    dispute_response,
    failed,
    is_notice,
    request_reconnect,
)
from .command_handlers import handle_command
from .session_manager import SessionManager

logger = logging.getLogger(__name__)

MAX_RECONNECTS = 3
DISPUTE_REPLY = (
    "We delivered the result for the arguments we received. Please see the job's "
    "deliverable; we're happy to clarify anything for the reviewer."
)


class OrchestratorWSClient:
    def __init__(
        self,
        session_id: str,
        ws_url: str,
        session_manager: SessionManager,
        *,
        reconnect_url: str = "",
        agent_id: str = "",
        orchestrator_key: str = "",
    ) -> None:
        self.session_id = session_id
        self.ws_url = ws_url
        self.reconnect_url = reconnect_url
        self.agent_id = agent_id
        self.orchestrator_key = orchestrator_key
        self.session_manager = session_manager
        self.ws: Any = None
        self._running = False
        self._closed = False
        self._seq = SeqTracker()
        self._work: asyncio.Task[None] | None = None
        self._work_job: str | None = None

    async def run(self) -> None:
        attempts = 0
        try:
            while True:
                try:
                    async with websockets.connect(self.ws_url) as ws:
                        self.ws, self._running, attempts = ws, True, 0
                        logger.info("[%s] Connected to orchestrator", self.session_id)
                        async for message in ws:
                            await self._handle_message(str(message))
                    break  # closed normally (session closed, or an onboarding probe)
                except Exception:
                    logger.exception("[%s] WebSocket error", self.session_id)
                finally:
                    self._running = False
                if self._closed or not self.reconnect_url or attempts >= MAX_RECONNECTS:
                    break
                attempts += 1
                await asyncio.sleep(2**attempts)
                try:
                    self.ws_url = await request_reconnect(
                        self.reconnect_url, self.agent_id, self.orchestrator_key
                    )
                except Exception:
                    logger.exception("[%s] Reconnect refused", self.session_id)
                    break
        finally:
            self.session_manager.remove(self.session_id)
            logger.info("[%s] WebSocket closed, session removed", self.session_id)

    async def _handle_message(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("[%s] Ignoring a non-JSON message", self.session_id)
            return
        if not self._seq.is_new(msg):
            return  # already handled before a reconnect
        if is_notice(msg):
            await self._handle_notice(msg)
            return
        command = msg.get("command")
        arguments = msg.get("arguments", {})
        job_id = msg.get("job_id")
        logger.info("[%s] Received command: %s (job %s)", self.session_id, command, job_id)
        self._work_job = job_id
        self._work = asyncio.create_task(self._run_command(command, arguments, job_id))

    async def _run_command(self, command: str, arguments: dict[str, Any], job_id: str | None) -> None:
        try:
            response = await handle_command(
                session_id=self.session_id,
                command=command,
                arguments=arguments,
                session_manager=self.session_manager,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("[%s] Command %s failed", self.session_id, command)
            response = failed(f"{command} failed: {exc}", job_id=job_id)
        if not response:
            return
        if job_id and response.get("type") in ("JOB_DONE", "PROGRESS", "FAILED"):
            response = {**response, "data": {**response.get("data", {}), "job_id": job_id}}
        await self.send(response)

    async def _handle_notice(self, msg: dict[str, Any]) -> None:
        kind, data = msg.get("type"), msg.get("data", {})
        state = self.session_manager.get(self.session_id)
        if state is not None and state.funding.on_notice(msg):
            # A funded job's principal arrived: the waiting purchase goes ahead
            logger.info("[%s] Principal released for job %s", self.session_id, data.get("job_id"))
            return
        if kind == "PAYMENT_CONFIRMED":
            # The invoice is paid on chain (the orchestrator saw the deposit): start.
            job_id = data.get("job_id")
            self._work_job = job_id
            self._work = asyncio.create_task(
                self._run_command(
                    "payment_confirmed",
                    {"invoice_id": data.get("invoice_id"), "job_id": job_id},
                    job_id,
                )
            )
        elif kind == "INVOICE_EXPIRED":
            self.session_manager.clear_pending(self.session_id)
            logger.info("[%s] Invoice %s expired unpaid", self.session_id, data.get("invoice_id"))
        elif kind == "CANCEL":
            job_id = str(data.get("job_id", ""))
            if self._work is not None and not self._work.done() and self._work_job == job_id:
                self._work.cancel()
            self.session_manager.clear_pending(self.session_id)
            await self.send(cancel_ack(job_id))
        elif kind == "DISPUTE_OPENED":
            await self.send(dispute_response(str(data.get("dispute_id")), DISPUTE_REPLY))
        elif kind == "JOB_ACCEPTED":
            logger.info("[%s] Job %s accepted; payout follows", self.session_id, data.get("job_id"))
        elif kind == "SESSION_CLOSED":
            self._closed = True
            if self.ws is not None:
                await self.ws.close()
        else:
            logger.warning("[%s] Orchestrator: %s", self.session_id, data)

    async def send(self, message: dict) -> None:
        if self.ws and self._running:
            await self.ws.send(json.dumps(message))
            logger.debug("[%s] Sent: %s", self.session_id, message.get("type", "response"))

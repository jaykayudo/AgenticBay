"use client";

import type { FeedEvent } from "@/components/chat/types";
import { api, unwrap } from "@/lib/api/client";

export type SocketStatus = "connecting" | "open" | "reconnecting" | "closed" | "gone";

type Handlers = {
  onEvent: (event: FeedEvent) => void;
  onThinking: (thinking: boolean) => void;
  onStatus: (status: SocketStatus) => void;
  /** The last seq the page has, so the server sends only what's newer. */
  lastSeq: () => number;
};

/**
 * The chat socket with the user agent (`/ws/user-agent/{id}`). Receives
 * `FEED_EVENT` and `AGENT_THINKING` frames; sends USER_MESSAGE, MODAL_RESPONSE and
 * CANCEL_SESSION. Reconnects with backoff (1–30 s), asking for a fresh token each
 * time; 4004 (the session is gone or closed) stops for good.
 */
export class SessionSocket {
  private ws: WebSocket | null = null;
  private attempt = 0;
  private stopped = false;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private queue: string[] = [];

  constructor(
    private readonly sessionId: string,
    private readonly handlers: Handlers
  ) {}

  async start(): Promise<void> {
    this.stopped = false;
    await this.connect();
  }

  stop(): void {
    this.stopped = true;
    clearTimeout(this.timer);
    this.ws?.close();
    this.ws = null;
  }

  send(
    type: "USER_MESSAGE" | "MODAL_RESPONSE" | "CANCEL_SESSION",
    data: Record<string, unknown> = {}
  ): void {
    const frame = JSON.stringify({ type, data });
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(frame);
    else this.queue.push(frame); // sent once the socket (re)opens
  }

  private async connect(): Promise<void> {
    if (this.stopped) return;
    this.handlers.onStatus(this.attempt ? "reconnecting" : "connecting");
    let url: string;
    try {
      const token = await unwrap(
        api.POST("/api/sessions/{session_id}/token", {
          params: { path: { session_id: this.sessionId } },
        })
      );
      url = `${token.ws_url}&afterSeq=${this.handlers.lastSeq()}`;
    } catch {
      this.retry();
      return;
    }
    const ws = new WebSocket(url);
    this.ws = ws;
    ws.onopen = () => {
      this.attempt = 0;
      this.handlers.onStatus("open");
      for (const frame of this.queue.splice(0)) ws.send(frame);
    };
    ws.onmessage = (message) => {
      let frame: { type?: string; data?: unknown };
      try {
        frame = JSON.parse(String(message.data));
      } catch {
        return;
      }
      if (frame.type === "FEED_EVENT" && frame.data) this.handlers.onEvent(frame.data as FeedEvent);
      else if (frame.type === "AGENT_THINKING") {
        this.handlers.onThinking((frame.data as { state?: string })?.state === "start");
      }
    };
    ws.onclose = (event) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.handlers.onThinking(false);
      if (this.stopped) return;
      if (event.code === 4004) {
        this.handlers.onStatus("gone");
        return;
      }
      this.retry();
    };
  }

  private retry(): void {
    if (this.stopped) return;
    this.attempt += 1;
    this.handlers.onStatus("reconnecting");
    const delay = Math.min(30_000, 1000 * 2 ** (this.attempt - 1));
    this.timer = setTimeout(() => void this.connect(), delay);
  }
}

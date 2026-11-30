"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import type { FeedEvent } from "@/components/chat/types";
import { api, unwrap } from "@/lib/api/client";
import { EMPTY_FEED, type FeedState, mergeFeed } from "@/lib/session/feed-store";
import { SessionSocket, type SocketStatus } from "@/lib/session/socket";

/** The session's feed (loaded, then live over the chat socket) and how to talk to the agent.
 * Nothing loads until `ready` (the session itself is known), so the feed loads once. */
export function useSessionChat(sessionId: string, live: boolean, ready = true) {
  const [feed, setFeed] = useState<FeedState>(EMPTY_FEED);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [thinking, setThinking] = useState(false);
  const [status, setStatus] = useState<SocketStatus>("connecting");
  const feedRef = useRef(feed);
  const socketRef = useRef<SessionSocket | null>(null);

  useEffect(() => {
    feedRef.current = feed;
  }, [feed]);

  useEffect(() => {
    if (!ready) return;
    let cancelled = false;
    (async () => {
      try {
        const page = await unwrap(
          api.GET("/api/sessions/{session_id}/feed", {
            params: { path: { session_id: sessionId } },
          })
        );
        if (cancelled) return;
        const next = mergeFeed(EMPTY_FEED, page.items as FeedEvent[], page.lastSeq);
        feedRef.current = next;
        setFeed(next);
        setLoaded(true);
        if (!live) return;
        const socket = new SessionSocket(sessionId, {
          onEvent: (event) => setFeed((state) => mergeFeed(state, [event])),
          onThinking: setThinking,
          onStatus: setStatus,
          lastSeq: () => feedRef.current.lastSeq,
        });
        socketRef.current = socket;
        await socket.start();
      } catch (err) {
        if (!cancelled) setError(err);
      }
    })();
    return () => {
      cancelled = true;
      socketRef.current?.stop();
      socketRef.current = null;
    };
  }, [sessionId, live, ready]);

  const send = useCallback(
    (
      type: "USER_MESSAGE" | "MODAL_RESPONSE" | "CANCEL_SESSION",
      data: Record<string, unknown> = {}
    ) => socketRef.current?.send(type, data),
    []
  );

  /** Change a card locally until the server's update arrives (an answer, a draft). */
  const patch = useCallback((seq: number, data: Record<string, unknown>) => {
    setFeed((state) => ({
      ...state,
      events: state.events.map((e) =>
        e.seq === seq ? ({ ...e, data: { ...e.data, ...data } } as FeedEvent) : e
      ),
    }));
  }, []);

  return { feed, loaded, error, thinking, status, send, patch };
}

import { useCallback, useEffect, useState } from "react";

import { health } from "../api/client";

export type BackendState = "connecting" | "waking" | "ready" | "unreachable";

export const SHOW_WAKING_AFTER_MS = 1_000; // a fast backend never shows "waking up"
export const PING_AGAIN_AFTER_MS = 3_000;
export const GIVE_UP_AFTER_MS = 180_000;

/**
 * Calls /healthz until the backend answers. It costs no model call and does not count for the
 * question limits, so it may repeat. A question is never repeated.
 */
export function useBackend(): { state: BackendState; retry: () => void } {
  const [state, setState] = useState<BackendState>("connecting");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let nextPing: ReturnType<typeof setTimeout> | undefined;

    const waking = setTimeout(() => setState("waking"), SHOW_WAKING_AFTER_MS);
    const giveUp = setTimeout(() => {
      stop();
      setState("unreachable");
    }, GIVE_UP_AFTER_MS);

    function stop() {
      controller.abort();
      clearTimeout(waking);
      clearTimeout(giveUp);
      clearTimeout(nextPing);
    }

    async function ping() {
      const result = await health({ signal });
      if (signal.aborted) return;
      if (result.ok && result.data.status === "ok") {
        stop();
        setState("ready");
      } else {
        nextPing = setTimeout(() => void ping(), PING_AGAIN_AFTER_MS);
      }
    }

    void ping();
    return stop;
  }, [attempt]);

  const retry = useCallback(() => {
    setState("connecting");
    setAttempt((n) => n + 1);
  }, []);

  return { state, retry };
}

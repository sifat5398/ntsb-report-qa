import { useCallback, useEffect, useState } from "react";

export type Wait = { total: number; left: number }; // seconds; left 0: the wait is over

/**
 * Counts down after a 429. It only counts: it never sends a question. The server decides
 * again at the next question.
 */
export function useWait() {
  const [until, setUntil] = useState<number | null>(null);
  const [wait, setWait] = useState<Wait | null>(null);

  const start = useCallback((seconds: number) => {
    setUntil(Date.now() + seconds * 1000);
    setWait({ total: seconds, left: seconds });
  }, []);
  const clear = useCallback(() => {
    setUntil(null);
    setWait(null);
  }, []);

  useEffect(() => {
    if (until === null) return;
    // From the clock, not by counting ticks: a browser slows down timers in a hidden tab.
    const timer = setInterval(() => {
      const left = Math.max(0, Math.ceil((until - Date.now()) / 1000));
      setWait((old) => old && { ...old, left });
      if (left === 0) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [until]);

  return { wait, start, clear };
}

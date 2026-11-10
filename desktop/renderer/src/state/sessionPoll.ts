export type PollClock = {
  clearTimeout: (id: number) => void;
  setTimeout: (fn: () => void, ms: number) => number;
};

export function createSessionPoll(clock: PollClock) {
  let generation = 0;
  let session: string | null = null;
  let timer: number | null = null;
  let inFlight = false;
  let afterSequence = 0;

  function release(): void {
    if (timer !== null) clock.clearTimeout(timer);
    timer = null;
    session = null;
    inFlight = false;
  }

  function stop(): void {
    release();
    generation += 1;
  }

  function shouldStart(sessionId: string): boolean {
    return !(session === sessionId && (timer !== null || inFlight));
  }

  function start(sessionId: string): { generation: number; started: boolean } {
    if (!shouldStart(sessionId)) return { generation, started: false };
    stop();
    session = sessionId;
    afterSequence = 0;
    return { generation, started: true };
  }

  function canCommit(sessionId: string, gen: number, currentSessionId: string | null): boolean {
    return gen === generation && session === sessionId && currentSessionId === sessionId;
  }

  function schedule(sessionId: string, gen: number, fn: () => void, ms: number): void {
    timer = clock.setTimeout(() => {
      timer = null;
      if (gen !== generation || session !== sessionId) return;
      fn();
    }, ms);
  }

  return {
    stop,
    release,
    start,
    shouldStart,
    canCommit,
    schedule,
    markInFlight(value: boolean): void {
      inFlight = value;
    },
    get afterSequence() {
      return afterSequence;
    },
    set afterSequence(value: number) {
      afterSequence = value;
    },
    get session() {
      return session;
    },
    get generation() {
      return generation;
    },
    get inFlight() {
      return inFlight;
    },
    get timer() {
      return timer;
    },
  };
}

export type SessionPoll = ReturnType<typeof createSessionPoll>;

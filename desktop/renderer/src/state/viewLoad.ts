export function createGenerationCounter() {
  let value = 0;
  return {
    next(): number {
      value += 1;
      return value;
    },
    isCurrent(token: number): boolean {
      return token === value;
    },
    get value() {
      return value;
    },
  };
}

export function viewMatches(
  state: { drawingId: string; renderKind: string; regionId: string | null },
  args: { drawingId: string; kind: string; regionId: string | null },
): boolean {
  if (state.drawingId !== args.drawingId || state.renderKind !== args.kind) return false;
  if (args.kind === "working_set") return state.regionId === args.regionId;
  return true;
}

export function cacheBustIfSame(src: string, previous: string | null, token: number): string {
  const prevBase = previous ? previous.replace(/[?&]r=\d+$/, "") : null;
  if (previous === src || prevBase === src) {
    return `${src}${src.includes("?") ? "&" : "?"}r=${token}`;
  }
  return src;
}

export function createSerialQueue() {
  let tail: Promise<void> = Promise.resolve();
  return function enqueue<T>(job: () => Promise<T>): Promise<T> {
    const run = tail.then(job, job);
    tail = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  };
}

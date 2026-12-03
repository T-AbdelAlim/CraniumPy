// runs `run(value)` one call at a time. while a call is busy, a new push
// replaces whatever was still waiting under the same key - so a drag that
// fires many moves while the server is working sends only the latest
// position next, and the replies come back in the order they were sent
// (the last one shown is always the last position).
export function createLatestQueue(run) {
  const waiting = new Map();
  let busy = false;

  async function drain() {
    if (busy) return;
    busy = true;
    try {
      while (waiting.size > 0) {
        const [key, value] = waiting.entries().next().value;
        waiting.delete(key);
        try {
          await run(value);
        } catch {
          // run() reports its own errors
        }
      }
    } finally {
      busy = false;
    }
  }

  return function push(key, value) {
    waiting.delete(key);
    waiting.set(key, value);
    drain();
  };
}

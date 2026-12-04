export const POLL_INTERVAL_MS = 3000;
export const REQUEST_TIMEOUT_MS = 10000;

export function startPolling({
  load,
  onData,
  onError,
  intervalMs = POLL_INTERVAL_MS,
  timeoutMs = REQUEST_TIMEOUT_MS,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (id) => clearTimeout(id),
  now = () => Date.now(),
}) {
  let stopped = false;
  let inFlightController = null;
  const timers = new Set();

  const schedule = (fn, delay) => {
    if (stopped) return;
    let timer;
    timer = setTimer(() => {
      timers.delete(timer);
      if (!stopped) fn();
    }, delay);
    timers.add(timer);
  };

  const run = () => {
    if (stopped || inFlightController) return;

    const startedAt = now();
    const controller = new AbortController();
    inFlightController = controller;
    let settled = false;
    let timeoutTimer;

    const finish = (value, succeeded) => {
      if (settled) return;
      settled = true;
      if (timeoutTimer !== undefined) {
        clearTimer(timeoutTimer);
        timers.delete(timeoutTimer);
      }
      if (inFlightController === controller) {
        inFlightController = null;
      }

      if (stopped) return;
      try {
        if (succeeded) onData(value);
        else onError?.();
      } catch {
        // A consumer error should not interrupt future polling.
      }

      const delay = Math.max(0, startedAt + intervalMs - now());
      schedule(run, delay);
    };

    timeoutTimer = setTimer(() => {
      timers.delete(timeoutTimer);
      if (!settled) {
        controller.abort();
        finish(undefined, false);
      }
    }, timeoutMs);
    timers.add(timeoutTimer);

    let request;
    try {
      request = load(controller.signal);
    } catch {
      finish(undefined, false);
      return;
    }

    Promise.resolve(request).then(
      (value) => finish(value, true),
      () => finish(undefined, false),
    );
  };

  run();

  return function stop() {
    if (stopped) return;
    stopped = true;
    inFlightController?.abort();
    inFlightController = null;
    for (const timer of timers) clearTimer(timer);
    timers.clear();
  };
}

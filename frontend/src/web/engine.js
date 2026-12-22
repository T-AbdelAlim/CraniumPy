// browser version: starts the Python worker and the service worker that
// routes /api/* to it. the app itself doesn't know the difference - it
// fetches /api/... exactly as it does against the desktop backend.

// what people see when the browser won't run a service worker - private
// windows in some browsers, managed browsers that switch them off
// (WebLoading.jsx adds "or use the desktop app" with a link to the latest release)
function noServiceWorker() {
  const err = new Error(
    "This browser doesn't allow CraniumPy to run here - it may be a private window, or service workers are switched off. " +
      "Open this page in a normal Chrome or Edge window,",
  )
  err.suggestDesktop = true
  return err
}

export async function startEngine(onStatus) {
  if (!("serviceWorker" in navigator)) throw noServiceWorker();
  // the service worker first: it also puts the page's network lock on the
  // python worker's own script (see sw.js), so that has to load through it
  onStatus?.("starting");
  try {
    await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  } catch (err) {
    console.error(err);
    throw noServiceWorker();
  }
  if (!navigator.serviceWorker.controller) {
    await new Promise((resolve) => navigator.serviceWorker.addEventListener("controllerchange", resolve, { once: true }));
  }

  const worker = new Worker(new URL("./pyWorker.js", import.meta.url), { type: "module" });
  worker.postMessage({ type: "start", trace: new URLSearchParams(location.search).has("trace") });
  const pending = new Map();
  const tasks = new Map();
  let nextTask = 0;
  const runTask = (message) =>
    new Promise((resolve, reject) => {
      const id = nextTask++;
      tasks.set(id, { resolve, reject });
      worker.postMessage({ ...message, id });
    });
  // what lib/localFolder.js uses: a folder or a file picked on this
  // computer, handed to the worker - read in this tab, never sent anywhere
  window.craniumpyEngine = {
    openFolder: (handle) => runTask({ type: "folder", handle }),
    putFile: (file) => runTask({ type: "file", file }),
    openExportFolder: (handle) => runTask({ type: "export-folder", handle }),
    mountFiles: (files) => runTask({ type: "mount", files }),
  };
  let nextId = 0;
  let resolveReady;
  let rejectReady;
  const ready = new Promise((resolve, reject) => {
    resolveReady = resolve;
    rejectReady = reject;
  });

  // while a job runs the worker can't answer anything else, so the polls
  // for its status and the live template fit are answered here, from what
  // python last sent out (see craniumpy_web._live_session). the request
  // that started the job gets its answer as soon as the job has started,
  // as it does from the desktop backend, so the app starts polling
  const live = new Map();
  const answerStarted = (statusPath, data) => {
    const session = statusPath.slice(0, -"status".length);
    for (const request of pending.values()) {
      if (!request.answered && request.method === "POST" && request.path.startsWith(session)) {
        request.answered = true;
        answer(request.port, data);
        return;
      }
    }
  };
  const answer = (port, { status, headers, body }) => {
    const copy = body.slice(0);
    port.postMessage({ status, headers, body: copy }, [copy]);
  };

  worker.onmessage = ({ data }) => {
    if (data.type === "task") {
      const { resolve, reject } = tasks.get(data.id);
      tasks.delete(data.id);
      if (data.error) reject(new Error(data.error));
      else resolve(data.result);
      return;
    }
    if (data.type === "live") {
      live.set(data.path, data);
      if (data.path.endsWith("/status")) answerStarted(data.path, data);
      return;
    }
    if (data.type === "live-end") {
      live.clear();
      return;
    }
    if (data.type === "status") {
      onStatus?.(data.text);
      if (data.text === "ready") resolveReady();
      if (data.text.startsWith("failed")) rejectReady(new Error(data.text));
      return;
    }
    const request = pending.get(data.id);
    pending.delete(data.id);
    if (request && !request.answered) {
      request.port.postMessage({ status: data.status, headers: data.headers, body: data.body }, [data.body]);
    }
  };

  navigator.serviceWorker.addEventListener("message", ({ data, ports }) => {
    if (data?.type !== "api") return;
    if (data.method === "GET" && live.has(data.path)) {
      answer(ports[0], live.get(data.path));
      return;
    }
    // a fit preview asked for before python has sent one: "not yet", rather
    // than a request that waits behind the whole job
    if (data.method === "GET" && pending.size && data.path.endsWith("/mesh/nicp-preview")) {
      const body = new TextEncoder().encode('{"detail": "no nicp fit in progress"}').buffer;
      answer(ports[0], { status: 409, headers: [["content-type", "application/json"]], body });
      return;
    }
    const id = nextId++;
    const { method, path, query, headers, body } = data;
    pending.set(id, { port: ports[0], method, path, answered: false });
    worker.postMessage({ id, method, path, query, headers, body }, body ? [body] : []);
  });

  navigator.serviceWorker.startMessages();
  await ready;
}

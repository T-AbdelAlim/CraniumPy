// browser version only: catches the page's /api/* requests (fetch, mesh
// loaders, download links) and hands them to the page, which runs them in
// its Python worker. they never go to the network.

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

async function pageFor(event) {
  const own = event.clientId && (await self.clients.get(event.clientId));
  if (own) return own;
  const pages = await self.clients.matchAll({ type: "window" });
  return pages[0];
}

async function relay(event) {
  const request = event.request;
  const page = await pageFor(event);
  if (!page) return new Response(JSON.stringify({ detail: "CraniumPy isn't open" }), { status: 503 });
  const url = new URL(request.url);
  const body = request.method === "GET" || request.method === "HEAD" ? null : await request.arrayBuffer();
  const channel = new MessageChannel();
  const answer = new Promise((resolve) => (channel.port1.onmessage = ({ data }) => resolve(data)));
  page.postMessage(
    {
      type: "api",
      method: request.method,
      path: url.pathname,
      query: url.search.slice(1),
      headers: [...request.headers],
      body,
    },
    body ? [channel.port2, body] : [channel.port2],
  );
  const { status, headers, body: out } = await answer;
  return new Response(status === 204 || status === 304 ? null : out, { status, headers });
}

// the network lock (see build_web.py): the page and the python worker may
// only connect to this address. the page also has it in index.html; a
// worker only takes it from its own script's response, so it's added here
const PAGE_POLICY = "default-src 'self'; connect-src 'self' blob: data:; img-src 'self' blob: data:; font-src 'self' data:; media-src 'self' blob:; worker-src 'self' blob:; frame-src 'self' blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; form-action 'self'; script-src 'self' 'wasm-unsafe-eval'";
const WORKER_POLICY = "default-src 'self'; connect-src 'self' blob: data:; img-src 'self' blob: data:; font-src 'self' data:; media-src 'self' blob:; worker-src 'self' blob:; frame-src 'self' blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; form-action 'self'; script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'";

async function locked(request, policy) {
  const response = await fetch(request);
  const headers = new Headers(response.headers);
  headers.set("Content-Security-Policy", policy);
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) {
    event.respondWith(relay(event));
  } else if (request.destination === "worker") {
    event.respondWith(locked(request, WORKER_POLICY));
  } else if (request.mode === "navigate") {
    event.respondWith(locked(request, PAGE_POLICY));
  }
});

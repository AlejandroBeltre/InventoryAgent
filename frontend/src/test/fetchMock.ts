import { vi } from "vitest";

import type { CurrentUser, MfaStatus, Role, TokenResponse } from "../api/types";

export interface RecordedCall {
  method: string;
  path: string;
  headers: Headers;
  body: unknown;
  /** The body when it is a file. */
  file?: Blob;
  credentials: RequestCredentials | undefined;
}

export type Handler = (call: RecordedCall) => Response | Promise<Response>;

export function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}

export function user(overrides: Partial<CurrentUser> = {}): CurrentUser {
  return {
    id: 7,
    email: "maria.perez@costanorte.example",
    locale: "en",
    state: "active",
    denial_reason: null,
    tenant: { id: 1, name: "Distribuidora Costa Norte", slug: "costa-norte", currency_code: null },
    role: "admin",
    can_approve_risky: false,
    ...overrides,
  };
}

export function userWithRole(role: Role): CurrentUser {
  return user({ role });
}

export function tokenBody(token: string, withUser?: CurrentUser, expiresIn = 600): TokenResponse {
  return { token_type: "Bearer", access_token: token, expires_in: expiresIn, ...(withUser === undefined ? {} : { user: withUser }) };
}

export function mfaStatus(overrides: Partial<MfaStatus> = {}): MfaStatus {
  return {
    enabled: true,
    enrolment_pending: false,
    required: false,
    required_reason: null,
    recovery_codes_remaining: 8,
    step_up: { fresh: false, max_age_minutes: 5 },
    ...overrides,
  };
}

export function apiError(status: number, code: string, detail = "server text", extra: Record<string, unknown> = {}): Response {
  return json(status, { code, detail, ...extra });
}

/**
 * Replace global fetch with a router. Keys are "METHOD /path". A handler may be an array: calls
 * are answered in order and the last one repeats. A key without a query also answers calls that have one. An unrouted call fails the test loudly.
 */
export function installFetch(routes: Record<string, Handler | Handler[]>): { calls: RecordedCall[]; count: (key: string) => number } {
  const calls: RecordedCall[] = [];
  const used = new Map<string, number>();
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const path = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    const method = init?.method ?? "GET";
    const key = `${method} ${path}`;
    const raw = init?.body;
    const call: RecordedCall = {
      method,
      path,
      headers: new Headers(init?.headers),
      body: typeof raw === "string" ? (JSON.parse(raw) as unknown) : undefined,
      ...(raw instanceof Blob ? { file: raw } : {}),
      credentials: init?.credentials,
    };
    calls.push(call);
    const routeKey = key in routes ? key : key.replace(/\?.*$/, "");
    const route = routes[routeKey];
    if (route === undefined) {
      throw new Error(`Unrouted fetch in test: ${key}`);
    }
    const index = used.get(routeKey) ?? 0;
    used.set(routeKey, index + 1);
    const handler = Array.isArray(route) ? (route[Math.min(index, route.length - 1)] as Handler) : route;
    return handler(call);
  });
  vi.stubGlobal("fetch", mock);
  return { calls, count: (key) => calls.filter((c) => `${c.method} ${c.path}` === key).length };
}

/**
 * Uploads go through XMLHttpRequest (fetch has no upload progress). This one answers from the same
 * routes as installFetch, after reporting that half of the file was sent.
 */
export function installUploads(): void {
  class FakeXhr {
    upload: { onprogress: ((event: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = { onprogress: null };
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    onabort: (() => void) | null = null;
    status = 0;
    responseText = "";
    private method = "";
    private path = "";
    private aborted = false;
    private readonly sent = new Headers();
    private received = new Headers();

    open(method: string, path: string): void {
      this.method = method;
      this.path = path;
    }
    setRequestHeader(name: string, value: string): void {
      this.sent.set(name, value);
    }
    getAllResponseHeaders(): string {
      return [...this.received].map(([name, value]) => `${name}: ${value}\r\n`).join("");
    }
    abort(): void {
      this.aborted = true;
      this.onabort?.();
    }
    send(body: Blob): void {
      this.upload.onprogress?.({ lengthComputable: true, loaded: body.size / 2, total: body.size });
      fetch(this.path, { method: this.method, headers: this.sent, body })
        .then(async (response) => {
          this.status = response.status;
          this.received = response.headers;
          this.responseText = await response.text();
          if (!this.aborted) {
            this.onload?.();
          }
        })
        .catch(() => {
          if (!this.aborted) {
            this.onerror?.();
          }
        });
    }
  }
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
}

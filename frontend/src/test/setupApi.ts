import { apiError, json, tokenBody, user, type Handler } from "./fetchMock";
import type { CurrentUser } from "../api/types";

/** Routes for a signed-in session: refresh at boot succeeds and /me answers. */
export function signedInRoutes(me: CurrentUser = user()): Record<string, Handler | Handler[]> {
  return {
    "POST /api/auth/token/refresh/": () => json(200, tokenBody("boot-access", me)),
    "GET /api/auth/me/": () => json(200, me),
    // The landing page is Items: an empty catalog unless the test says otherwise.
    "GET /api/items/": () => json(200, { count: 0, next: null, previous: null, results: [] }),
    "GET /api/units/": () => json(200, { results: [] }),
    // Items asks whether the last import failed: nobody imported anything yet.
    "GET /api/imports/": () => json(200, { count: 0, next: null, previous: null, results: [] }),
  };
}

/** Routes for a visitor with no session: the boot refresh answers 401 refresh_token_missing. */
export function anonymousRoutes(): Record<string, Handler | Handler[]> {
  return {
    "POST /api/auth/token/refresh/": () => apiError(401, "refresh_token_missing", "There is no refresh token."),
  };
}

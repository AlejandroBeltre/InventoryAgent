// Client-side checks that the design shows before a request (flows.md "Forms"). The server
// stays the authority; these only avoid a round trip and give the localised message.

export const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

export function isEmailShaped(value: string): boolean {
  return EMAIL_PATTERN.test(value.trim());
}

/**
 * A path inside this app, or null. Blocks open redirects through the `from` state (S2-07 review F2).
 * Browsers delete tab, CR and LF from URLs, so "/<TAB>/evil.com" would become "//evil.com":
 * every control character, space and backslash is refused, and the result must still resolve to
 * this origin with the same path.
 */
export function safeInternalPath(candidate: unknown, origin: string = window.location.origin): string | null {
  if (typeof candidate !== "string" || candidate === "") {
    return null;
  }
  // eslint-disable-next-line no-control-regex -- the point is to reject control characters
  if (!candidate.startsWith("/") || candidate.startsWith("//") || /[\u0000-\u0020\u007F-\u009F\\\u200B-\u200F\u2028\u2029\uFEFF]/.test(candidate)) {
    return null;
  }
  // Encoded slash, backslash, control characters and double encoding have no business in an app path.
  if (/%(?:2f|5c|[01][0-9a-f]|7f|25)/i.test(candidate)) {
    return null;
  }
  try {
    const resolved = new URL(candidate, origin);
    const noFragment = candidate.split("#")[0] ?? candidate;
    if (resolved.origin !== origin || resolved.pathname + resolved.search !== noFragment.replace(/\?$/, "")) {
      return null;
    }
  } catch {
    return null;
  }
  return candidate;
}

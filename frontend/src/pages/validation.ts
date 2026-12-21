// Client-side checks that the design shows before a request (flows.md "Forms"). The server
// stays the authority; these only avoid a round trip and give the localised message.

export const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

export function isEmailShaped(value: string): boolean {
  return EMAIL_PATTERN.test(value.trim());
}

/** A path inside this app, or null. Blocks open redirects through the `from` state. */
export function safeInternalPath(candidate: unknown): string | null {
  if (typeof candidate !== "string" || !candidate.startsWith("/") || candidate.startsWith("//") || candidate.includes("\\")) {
    return null;
  }
  return candidate;
}

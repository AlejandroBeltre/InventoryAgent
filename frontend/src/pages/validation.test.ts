import { describe, expect, test } from "vitest";

import { safeInternalPath } from "./validation";

const ORIGIN = "https://app.example.com";

describe("safeInternalPath", () => {
  test.each([
    ["//evil.com"],
    ["/\\evil.com"],
    ["/\t/evil.com"],
    ["/\n/evil.com"],
    ["/\r/evil.com"],
    ["/ /evil.com"],
    ["/%2f/evil.com"],
    ["/%5cevil.com"],
    ["/%252f/evil.com"],
    ["javascript:alert(1)"],
    ["https://evil.com"],
    ["http://evil.com/items"],
    ["///evil.com"],
    ["/..//evil.com"],
    ["/\u2215evil.com"],
    ["/\u200B/evil.com"],
    ["/\u0000/evil.com"],
    ["\\\\evil.com"],
    ["evil.com"],
    [""],
    [null],
    [undefined],
    [42],
    [{ pathname: "/items" }],
  ])("rejects %j", (input) => {
    expect(safeInternalPath(input, ORIGIN)).toBeNull();
  });

  test.each([["/items"], ["/items?x=1"], ["/purchases?status=pending&page=2"], ["/"], ["/a/b/c"]])("accepts %s", (input) => {
    expect(safeInternalPath(input, ORIGIN)).toBe(input);
  });
});

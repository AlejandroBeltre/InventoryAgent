import { describe, expect, test } from "vitest";

import { applyTheme, initTheme, readThemePreference, setThemePreference } from "./theme";

describe("theme preference", () => {
  test("defaults to following the system: no data-theme attribute", () => {
    initTheme();
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
    expect(readThemePreference()).toBe("system");
  });

  test("an explicit choice is applied and remembered on this device", () => {
    setThemePreference("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(window.localStorage.getItem("inventory.theme")).toBe("dark");
    document.documentElement.removeAttribute("data-theme");
    initTheme();
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  test("going back to system clears the choice", () => {
    setThemePreference("light");
    setThemePreference("system");
    expect(window.localStorage.getItem("inventory.theme")).toBeNull();
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });

  test("garbage in storage is ignored", () => {
    window.localStorage.setItem("inventory.theme", "purple");
    expect(readThemePreference()).toBe("system");
    applyTheme("system");
  });
});

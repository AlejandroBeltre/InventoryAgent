import { useEffect, useRef, type RefObject } from "react";

/**
 * After a route change focus moves to <main> so keyboard and screen reader users start at the new
 * page (flows.md). Not on first load, and not when a control inside main already took focus
 * (the login form focuses its email field).
 */
export function useFocusMainOnNavigate(main: RefObject<HTMLElement | null>, pathname: string): void {
  const previous = useRef(pathname);
  useEffect(() => {
    if (previous.current === pathname) {
      return;
    }
    previous.current = pathname;
    const element = main.current;
    if (element !== null && !element.contains(document.activeElement)) {
      element.focus();
    }
  }, [main, pathname]);
}

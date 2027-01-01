import { useEffect } from "react";
import { useHref } from "react-router";

/**
 * While `active`, a link to another page of the app calls `ask` with its path in place of going
 * there, and the browser asks before the tab closes or loads again.
 */
export function useGuardedLinks(active: boolean, ask: (path: string) => void): void {
  const base = useHref("/").replace(/\/$/, "");
  useEffect(() => {
    if (!active) {
      return undefined;
    }
    const onClick = (event: MouseEvent): void => {
      const link = event.target instanceof Element ? event.target.closest("a") : null;
      const opensElsewhere = event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;
      if (link === null || opensElsewhere || link.target === "_blank" || link.origin !== window.location.origin || link.getAttribute("href")?.startsWith("#") === true) {
        return;
      }
      event.preventDefault(); // the router leaves a click alone that was prevented
      ask(`${link.pathname.slice(base.length)}${link.search}${link.hash}`);
    };
    const onUnload = (event: BeforeUnloadEvent): void => {
      event.preventDefault();
    };
    document.addEventListener("click", onClick, true);
    window.addEventListener("beforeunload", onUnload);
    return () => {
      document.removeEventListener("click", onClick, true);
      window.removeEventListener("beforeunload", onUnload);
    };
  }, [active, ask, base]);
}

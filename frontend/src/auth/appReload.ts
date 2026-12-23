/**
 * Reload the whole app into whatever identity the cookie now holds. Used when another tab signed
 * in as a different user (S2-07 review F1): this tab drops all state instead of mixing identities.
 * A seam so tests can observe it.
 */
export const appReload = {
  run: (): void => {
    window.location.reload();
  },
};

/** Copy to the clipboard. When the browser refuses, select the text instead and answer false, so
 * the screen never says "Copied" for something that was not. */
export async function copyText(text: string, shownIn: HTMLElement | null): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    if (shownIn !== null) {
      window.getSelection()?.selectAllChildren(shownIn);
    }
    return false;
  }
}

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";

import { Dialog } from "./Dialog";

function open(sticky: boolean): { dialog: HTMLDialogElement; onClose: ReturnType<typeof vi.fn<() => void>> } {
  const onClose = vi.fn<() => void>();
  render(
    <Dialog titleId="t" alert sticky={sticky} onClose={onClose}>
      <h2 id="t">{"x"}</h2>
      <button type="button">{"y"}</button>
    </Dialog>,
  );
  return { dialog: screen.getByRole("alertdialog"), onClose };
}

describe("the browser never closes a dialog by itself (S2-33 review F6)", () => {
  test.each([
    [false, 2],
    [true, 0],
  ])("Escape is always prevented and asks the owner (sticky: %s)", (sticky, asked) => {
    const { dialog, onClose } = open(sticky);
    const button = screen.getByRole("button");
    expect(fireEvent.keyDown(button, { key: "Escape" })).toBe(false); // false: default prevented
    expect(fireEvent.keyDown(button, { key: "Escape" })).toBe(false);
    expect(onClose).toHaveBeenCalledTimes(asked);
    expect(dialog).toHaveAttribute("open");
  });

  test.each([
    [false, 1],
    [true, 0],
  ])("a dialog the browser closed is shown again (sticky: %s)", (sticky, asked) => {
    const { dialog, onClose } = open(sticky);
    dialog.showModal = () => {
      dialog.setAttribute("open", "");
    };
    dialog.removeAttribute("open");
    fireEvent(dialog, new Event("close"));
    expect(dialog).toHaveAttribute("open");
    expect(onClose).toHaveBeenCalledTimes(asked);
  });
});

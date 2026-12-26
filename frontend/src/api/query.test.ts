import { expect, test } from "vitest";

import { allPages } from "./query";
import type { Page } from "./types";

type Row = { id: number };
const rows = (from: number, to: number): Row[] => Array.from({ length: to - from + 1 }, (_, index) => ({ id: from + index }));

test("every page is read, in order", async () => {
  const all = rows(1, 250);
  const read = await allPages((page) => Promise.resolve<Page<Row>>({ count: 250, results: all.slice((page - 1) * 100, page * 100) }));
  expect(read).toEqual(all);
});

test("a row that leaves between two pages makes it read again, so none is missed", async () => {
  let all = rows(1, 150);
  let asked = 0;
  const read = await allPages((page) => {
    asked += 1;
    const answer = { count: all.length, results: all.slice((page - 1) * 100, page * 100) };
    if (asked === 1) {
      all = all.filter(({ id }) => id !== 5); // row 101 moves to page 1, which was read already
    }
    return Promise.resolve(answer);
  });
  expect(read).toEqual(all);
  expect(asked).toBe(4);
});

test("a list that never adds up fails instead of coming back short", async () => {
  await expect(allPages(() => Promise.resolve({ count: 3, results: rows(1, 2) }))).rejects.toThrow("kept changing");
});

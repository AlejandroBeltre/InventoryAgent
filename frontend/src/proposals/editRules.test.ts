import { describe, expect, test } from "vitest";

import type { ProposalLine } from "../api/types";
import { quantityProblem, sameQuantity, totalOf } from "./editRules";
import { RICE_LINE } from "./proposalFixtures";

const line = (moq: string, pack: string, quantity = "9999.000"): ProposalLine => ({ ...RICE_LINE, quantity, pack_size: pack, plan: { ...RICE_LINE.plan, inputs: { ...RICE_LINE.plan.inputs, moq } } });

/** The same cases as the API's own test (backend/tests/test_proposal_edit.py). */
describe("the quantities that a supplier accepts", () => {
  test.each([
    ["20", "10", "20", []],
    ["20", "10", "130", []],
    ["20", "10", "10", ["20"]],
    ["20", "10", "19.999", ["20"]],
    ["20", "10", "45", ["40", "50"]],
    ["20", "10", "20.001", ["20", "30"]],
    ["25", "10", "25", ["30"]], // the minimum is not whole packs itself
    ["25", "10", "24", ["30"]],
    ["1", "12", "5", ["12"]],
    ["12.5", "2.5", "17.5", []],
    ["12.5", "2.5", "13", ["12.5", "15"]],
    ["0.001", "0.001", "0.003", []],
    ["1", "0.333", "99999999998", ["99999999997.902", "99999999998.235"]],
  ])("minimum %s, pack %s: %s", (moq, pack, asked, nearest) => {
    const problem = quantityProblem(line(moq, pack), asked);
    expect(problem?.nearest ?? []).toEqual(nearest);
    expect(problem === null).toBe(nearest.length === 0);
  });

  test("a quantity that did not change passes, also when the supplier would refuse it", () => {
    expect(quantityProblem(line("20", "10", "13.000"), "13")).toBeNull();
  });

  test("with another supplier part since, the server judges", () => {
    expect(quantityProblem({ ...line("20", "10"), supplier_part: 77 }, "3")).toBeNull();
  });

  test.each(["", "0", "-10", "1,5", "abc", "1.0001"])("not a quantity: %j", (text) => {
    expect(quantityProblem(line("20", "10"), text)?.kind).toBe("typed");
  });
});

test("the same quantity, written in two ways", () => {
  expect(sameQuantity("30", "30.000")).toBe(true);
  expect(sameQuantity("0.5", "0.499")).toBe(false);
});

test("the total rounds each line to cents, half up, as the API does", () => {
  expect(totalOf([])).toBe("0.00");
  expect(totalOf([{ quantity: "1", unitCost: "0.0050" }, { quantity: "1", unitCost: "0.0050" }])).toBe("0.02");
  expect(totalOf([{ quantity: "30.000", unitCost: "245.5000" }, { quantity: "46.000", unitCost: "61.5217" }])).toBe("10195.00");
  expect(totalOf([{ quantity: "99999999999.999", unitCost: "0.1" }])).toBe("10000000000.00");
});

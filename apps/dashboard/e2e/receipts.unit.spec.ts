import { expect, test } from "@playwright/test";

import { cad, fromCents, toCents } from "../src/lib/receipts";

test("cents read as Canadian dollars", () => {
  expect(cad(123456)).toBe("$1,234.56");
  expect(cad(5)).toBe("$0.05");
  expect(cad(null)).toBe("—");
});

test("typed amounts become cents, and anything else is refused", () => {
  expect(toCents("12.5")).toBe(1250);
  expect(toCents("$1,234.56")).toBe(123456);
  expect(toCents(" 7 ")).toBe(700);
  expect(toCents("0.1")).toBe(10);
  expect(toCents("19.99")).toBe(1999);
  expect(toCents("")).toBeNull();
  expect(toCents("12.345")).toBeUndefined();
  expect(toCents("abc")).toBeUndefined();
  expect(toCents("1e5")).toBeUndefined();
});

test("cents fill an amount box", () => {
  expect(fromCents(2100)).toBe("21.00");
  expect(fromCents(null)).toBe("");
  expect(toCents(fromCents(1999))).toBe(1999);
});

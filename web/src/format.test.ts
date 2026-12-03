import { deadline, money, parseCents } from "./format";

describe("money", () => {
  it.each([
    [0, "$0.00"],
    [5, "$0.05"],
    [123456, "$1,234.56"],
    [100, "$1.00"],
    [-2599, "-$25.99"],
    [99999999999, "$999,999,999.99"],
  ])("%i cents -> %s", (cents, text) => {
    expect(money(cents)).toBe(text);
  });
});

describe("parseCents", () => {
  it.each([
    ["12", 1200],
    ["12.3", 1230],
    ["12.34", 1234],
    ["$1,200.05", 120005],
    [" 0.10 ", 10],
    ["0.29", 29], // 0.29 * 100 is 28.999… in floating point; we never multiply the fraction
  ])("%s -> %i", (input, cents) => {
    expect(parseCents(input)).toBe(cents);
  });

  it.each(["", "abc", "1.234", "-5", "1e3", "12.", ".5"])("rejects %j", (input) => {
    expect(parseCents(input)).toBeNull();
  });
});

describe("deadline", () => {
  it("labels and ranks urgency", () => {
    expect(deadline(null)).toEqual({ label: "No deadline", urgency: "none" });
    expect(deadline(-1)).toEqual({ label: "Overdue 1 business day", urgency: "overdue" });
    expect(deadline(-3).label).toBe("Overdue 3 business days");
    expect(deadline(0)).toEqual({ label: "Due today", urgency: "today" });
    expect(deadline(1)).toEqual({ label: "1 business day left", urgency: "soon" });
    expect(deadline(2).urgency).toBe("soon");
    expect(deadline(3)).toEqual({ label: "3 business days left", urgency: "ok" });
  });
});

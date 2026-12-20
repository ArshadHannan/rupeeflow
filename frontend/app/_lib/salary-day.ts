/**
 * Salary day: when the user is paid each month. Used as the "payday week"
 * factor in the spending forecast (Chronos-2), which was the most useful
 * single factor in the model evaluation.
 *
 * 1-31: day of the month (a day past the month's end means its last day).
 * "last": last working day of the month.
 * "none": no regular salary; the payday factor is left out.
 */
export type SalaryDay = number | "last" | "none";

export const SALARY_DAY_OPTIONS: { value: string; label: string }[] = [
  ...Array.from({ length: 31 }, (_, i) => ({
    value: String(i + 1),
    label: `${ordinal(i + 1)} of the month`,
  })),
  { value: "last", label: "Last working day of the month" },
  { value: "none", label: "I don't get a regular salary" },
];

function ordinal(day: number) {
  const suffix =
    day % 100 >= 11 && day % 100 <= 13
      ? "th"
      : ({ 1: "st", 2: "nd", 3: "rd" } as Record<number, string>)[day % 10] ?? "th";
  return `${day}${suffix}`;
}

export function isSalaryDay(value: unknown): value is SalaryDay {
  return (
    value === "last" ||
    value === "none" ||
    (typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 31)
  );
}

/** Select value ("25", "last", "none") to SalaryDay; null if empty or invalid. */
export function parseSalaryDay(value: string): SalaryDay | null {
  if (value === "last" || value === "none") return value;
  const day = Number(value);
  return isSalaryDay(day) ? day : null;
}

export function salaryDayToValue(salaryDay: SalaryDay | null): string {
  return salaryDay === null ? "" : String(salaryDay);
}

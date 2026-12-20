/** Stored amounts are strings saved with or without thousands separators; show them all as "7,183". */
export function formatAmount(value: string | number | undefined | null) {
  if (value === undefined || value === null || value === "") return "0";
  const amount = typeof value === "number" ? value : Number(value.replace(/,/g, ""));
  return Number.isFinite(amount)
    ? amount.toLocaleString("en-US", { maximumFractionDigits: 2 })
    : String(value);
}

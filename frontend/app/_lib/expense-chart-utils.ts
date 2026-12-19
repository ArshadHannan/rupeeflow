import type { Receipt } from "./use-receipts";

export type ExpenseChartPoint = {
  budgetPace: number;
  cumulativeSpent: number | null;
  /** Forecast cumulative spend (Chronos), from today onwards; null where there is no forecast. */
  forecastCumulative: number | null;
  day: number;
  label: string;
};

/** Expected spend per day, keyed by local YYYY-MM-DD. */
export type DailyForecast = Map<string, number>;

function toDateKey(year: number, month: number, day: number) {
  return `${year}-${String(month + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

function getReceiptAmount(receipt: Receipt) {
  if (typeof receipt.total_amount_value === "number") {
    return receipt.total_amount_value;
  }

  return Number(receipt.total_amount.replace(/,/g, "")) || 0;
}

function getLocalDateParts(iso: string) {
  const date = new Date(iso);

  return {
    day: date.getDate(),
    month: date.getMonth(),
    year: date.getFullYear(),
  };
}

export function buildMonthlyExpenseChart(
  receipts: Receipt[],
  monthlyBudget: number,
  referenceDate = new Date(),
  dailyForecast?: DailyForecast,
  isFutureMonth = false,
): ExpenseChartPoint[] {
  const year = referenceDate.getFullYear();
  const month = referenceDate.getMonth();
  // In a future month nothing has been spent yet: the forecast starts on day 1.
  const today = isFutureMonth ? 0 : referenceDate.getDate();
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const monthLabel = referenceDate.toLocaleDateString("en-US", { month: "short" });

  const dailySpend = new Map<number, number>();

  for (const receipt of receipts) {
    const parts = getLocalDateParts(receipt.created_at);

    if (parts.year !== year || parts.month !== month) {
      continue;
    }

    const amount = getReceiptAmount(receipt);
    dailySpend.set(parts.day, (dailySpend.get(parts.day) ?? 0) + amount);
  }

  const points: ExpenseChartPoint[] = [];
  let runningTotal = 0;
  let forecastTotal: number | null = null;

  for (let day = 1; day <= daysInMonth; day += 1) {
    runningTotal += dailySpend.get(day) ?? 0;

    const budgetPace =
      daysInMonth <= 1
        ? monthlyBudget
        : (monthlyBudget * (day - 1)) / (daysInMonth - 1);

    points.push({
      day,
      label:
        day === 1 || day === daysInMonth
          ? `${monthLabel} ${day}`
          : `${monthLabel} ${String(day).padStart(2, "0")}`,
      budgetPace,
      cumulativeSpent: day <= today ? runningTotal : null,
      forecastCumulative: null,
    });

    // Forecast line: starts at today's actual total (so it joins the green line),
    // then adds the expected spend of each following day.
    const point = points[points.length - 1];
    if (dailyForecast && dailyForecast.size > 0) {
      if (day === today && !isFutureMonth) {
        forecastTotal = runningTotal;
        point.forecastCumulative = forecastTotal;
      } else if (day > today) {
        const expected = dailyForecast.get(toDateKey(year, month, day));
        if (expected !== undefined && (forecastTotal !== null || isFutureMonth)) {
          forecastTotal = (forecastTotal ?? 0) + expected;
          point.forecastCumulative = Math.round(forecastTotal);
        } else {
          forecastTotal = null; // gap in the forecast: stop the line
        }
      }
    }
  }

  // Only a starting point and no forecast days after it: hide the line.
  if (points.filter((p) => p.forecastCumulative !== null).length < 2) {
    for (const p of points) p.forecastCumulative = null;
  }

  return points;
}

export function getPredictedEndOfMonthSpend(
  chartPoints: ExpenseChartPoint[],
  referenceDate = new Date(),
) {
  // Chronos forecast: where the forecast line ends on the last day of the month.
  const lastForecast = chartPoints[chartPoints.length - 1]?.forecastCumulative;
  if (lastForecast !== null && lastForecast !== undefined) {
    return Math.round(lastForecast);
  }

  // Fallback: straight-line estimate from spending so far.
  const today = referenceDate.getDate();
  const daysInMonth = chartPoints.length;
  const todayPoint = chartPoints.find((point) => point.day === today);
  const spentSoFar = todayPoint?.cumulativeSpent ?? 0;

  if (today <= 0 || daysInMonth <= 0 || spentSoFar <= 0) {
    return 0;
  }

  return Math.round((spentSoFar / today) * daysInMonth);
}

export function shouldShowChartXTickLabel(
  index: number,
  total: number,
  day: number,
  today: number,
) {
  if (total <= 1) {
    return true;
  }

  if (index === 0 || index === total - 1) {
    return true;
  }

  if (day > today) {
    return true;
  }

  return index % 5 === 0;
}

export function getChartXAxisTickDays(
  chartPoints: ExpenseChartPoint[],
  referenceDate = new Date(),
) {
  const today = referenceDate.getDate();

  return chartPoints
    .filter((point, index) =>
      shouldShowChartXTickLabel(index, chartPoints.length, point.day, today),
    )
    .map((point) => point.day);
}

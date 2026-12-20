"use client";

import { LineChart, lineClasses } from "@mui/x-charts/LineChart";
import { CalendarRange, LineChart as LineChartIcon, Sigma } from "lucide-react";
import { useForecast } from "../../../_lib/use-forecast";
import { Alert } from "../../../_components/ui/alert";
import { Badge } from "../../../_components/ui/badge";
import { Card, CardDescription, CardHeader, CardTitle } from "../../../_components/ui/card";
import { DashboardSkeleton } from "../../../_components/ui/loading-state";
import { StatCard } from "../../../_components/ui/stat-card";

const formatAmount = (amount: number) => `${Math.round(amount).toLocaleString("en-US")} Rs`;

function monthLabel(monthKey: string) {
  const [year, month] = monthKey.split("-").map(Number);
  return new Date(year, month - 1).toLocaleDateString("en-US", {
    month: "short",
    year: "2-digit",
  });
}

function modelLabel(model: string | null, fallbackReason?: string | null) {
  if (!model) return null;
  if (model === "baseline") {
    return fallbackReason ? `Baseline · ${fallbackReason}` : "Baseline";
  }
  if (model.includes("chronos-2")) return "Chronos-2 · calendar factors";
  if (model.includes("chronos-bolt")) {
    return fallbackReason ? `Chronos-Bolt · ${fallbackReason}` : "Chronos-Bolt";
  }
  return model;
}

export default function ForecastContent() {
  const { error, forecast, loading } = useForecast();

  if (loading) return <DashboardSkeleton />;
  if (error) return <Alert variant="error">Error: {error}</Alert>;
  if (!forecast) return null;

  if (forecast.status === "insufficient_data") {
    return (
      <Card padding="md">
        <CardHeader>
          <div>
            <CardTitle>12-month spending forecast</CardTitle>
            <CardDescription>
              The forecast starts once you have {Math.round(forecast.min_history_days / 7)}{" "}
              weeks (about 3 months) of expenses. You have{" "}
              {Math.floor(forecast.history_days / 7)} week
              {Math.floor(forecast.history_days / 7) === 1 ? "" : "s"} so far — keep
              adding receipts.
            </CardDescription>
          </div>
        </CardHeader>
      </Card>
    );
  }

  const months = forecast.months;
  const annual = forecast.annual ?? { p10: 0, p50: 0, p90: 0 };
  const label = modelLabel(forecast.model, forecast.fallback_reason);

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        <StatCard
          accent
          hint="Expected total spend over the next 12 months"
          icon={<Sigma className="size-5" strokeWidth={1.75} />}
          label="Next 12 months"
          value={formatAmount(annual.p50)}
        />
        <StatCard
          hint="80% of outcomes fall in this range"
          icon={<CalendarRange className="size-5" strokeWidth={1.75} />}
          label="Likely range"
          value={`${Math.round(annual.p10 / 1000)}k – ${Math.round(annual.p90 / 1000)}k`}
        />
        <StatCard
          hint={`Based on the last ${forecast.history_days} days (${formatAmount(forecast.history_total)})`}
          icon={<LineChartIcon className="size-5" strokeWidth={1.75} />}
          label="Average per month"
          value={formatAmount(annual.p50 / 12)}
        />
      </div>

      <Card padding="md">
        <CardHeader>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <CardTitle>12-month spending forecast</CardTitle>
              {label ? <Badge variant="primary">{label}</Badge> : null}
              {forecast.data_source === "fake" ? <Badge variant="muted">demo data</Badge> : null}
            </div>
            <CardDescription>
              Monthly spend forecast from up to your last 6 months of expenses. The
              shaded band is the likely range (10th–90th percentile).
            </CardDescription>
          </div>
        </CardHeader>

        <div className="h-[320px] w-full">
          <LineChart
            colors={["#59b655", "#59b655", "#59b655"]}
            grid={{ horizontal: true, vertical: false }}
            hideLegend
            margin={{ bottom: 4, left: 4, right: 20, top: 12 }}
            series={[
              {
                id: "bandLow",
                stack: "band",
                area: true,
                showMark: false,
                data: months.map((m) => m.p10),
                label: "Low (p10)",
                valueFormatter: (value) => (value === null ? "" : formatAmount(value)),
              },
              {
                id: "bandHigh",
                stack: "band",
                area: true,
                showMark: false,
                data: months.map((m) => m.p90 - m.p10),
                label: "High (p90)",
                valueFormatter: (_value, { dataIndex }) => formatAmount(months[dataIndex].p90),
              },
              {
                id: "expected",
                showMark: true,
                data: months.map((m) => m.p50),
                label: "Expected",
                valueFormatter: (value) => (value === null ? "" : formatAmount(value)),
              },
            ]}
            sx={{
              [`& .${lineClasses.area}[data-series="bandLow"]`]: { fillOpacity: 0 },
              [`& .${lineClasses.area}[data-series="bandHigh"]`]: { fillOpacity: 0.15 },
              [`& .${lineClasses.line}[data-series="bandLow"], & .${lineClasses.line}[data-series="bandHigh"]`]: {
                strokeOpacity: 0,
              },
              [`& .${lineClasses.line}[data-series="expected"]`]: { strokeWidth: 2.5 },
              "& .MuiChartsAxis-line": { stroke: "var(--border)" },
              "& .MuiChartsAxis-tick": { stroke: "var(--border)" },
              "& .MuiChartsAxis-tickLabel, & .MuiChartsAxis-tickLabel tspan": {
                fill: "var(--text-tertiary) !important",
                fontFamily: "var(--font-geist-sans)",
                fontSize: "11px",
              },
              "& .MuiChartsGrid-line": {
                stroke: "var(--border)",
                strokeDasharray: "3 6",
                strokeOpacity: 0.35,
              },
            }}
            xAxis={[
              {
                data: months.map((m) => m.month),
                scaleType: "point",
                valueFormatter: (value: string) => monthLabel(value),
              },
            ]}
            yAxis={[
              {
                valueFormatter: (value: number) => `${Math.round(Number(value) / 1000)}k`,
                width: 48,
              },
            ]}
          />
        </div>
      </Card>
    </div>
  );
}

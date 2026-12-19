"use client";

import { useEffect, useState } from "react";
import { useReceiptsRefreshKey } from "./receipts-refresh-context";

export type ForecastMonth = {
  month: string; // YYYY-MM
  p10: number;
  p50: number;
  p90: number;
};

export type Forecast = {
  status: "ok" | "insufficient_data";
  model: string | null;
  fallback_reason?: string | null;
  history_days: number;
  history_total: number;
  min_history_days: number;
  months: ForecastMonth[];
  annual?: { p10: number; p50: number; p90: number };
  daily?: { date: string; p50: number }[]; // expected spend per day from tomorrow (dashboard line)
  generated_at?: string;
  data_source?: "backend" | "fake";
};

export function useForecast() {
  const refreshKey = useReceiptsRefreshKey();
  const [forecast, setForecast] = useState<Forecast | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function fetchForecast() {
      try {
        setLoading(true);
        setError(null);
        const response = await fetch("/api/forecast");
        const data = await response.json().catch(() => null);

        if (!response.ok) {
          throw new Error(data?.error || "Failed to load forecast");
        }

        if (!cancelled) setForecast(data);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Unknown error");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    fetchForecast();
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  return { error, forecast, loading };
}

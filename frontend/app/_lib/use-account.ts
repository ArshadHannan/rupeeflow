"use client";

import { useCallback, useEffect, useState } from "react";
import { isSalaryDay, type SalaryDay } from "./salary-day";

type AccountDataSource = "backend" | "fake";

type AccountUpdate = {
  monthly_budget?: number;
  salary_day?: SalaryDay;
};

export function useAccount() {
  const [monthlyBudget, setMonthlyBudget] = useState<number | null>(null);
  const [salaryDay, setSalaryDay] = useState<SalaryDay | null>(null);
  const [onboarded, setOnboarded] = useState(false);
  const [dataSource, setDataSource] = useState<AccountDataSource>("backend");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const applyAccount = useCallback((data: Record<string, unknown>) => {
    const budget = typeof data.monthly_budget === "number" ? data.monthly_budget : null;
    const salary = isSalaryDay(data.salary_day) ? data.salary_day : null;

    setMonthlyBudget(budget);
    setSalaryDay(salary);
    // Onboarding asks for both the budget and the salary day.
    setOnboarded(Boolean(data.onboarded && budget !== null && salary !== null));
    setDataSource(data.data_source === "fake" ? "fake" : "backend");
  }, []);

  const fetchAccount = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);

      const response = await fetch("/api/account");

      if (!response.ok) {
        const errorData = await response.json().catch(() => null);
        throw new Error(errorData?.error || "Failed to load account");
      }

      applyAccount(await response.json());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unknown error");
      console.error("Error fetching account:", err);
    } finally {
      setLoading(false);
    }
  }, [applyAccount]);

  useEffect(() => {
    fetchAccount();
  }, [fetchAccount]);

  const saveAccount = useCallback(
    async (update: AccountUpdate, fallbackError: string) => {
      try {
        setSaving(true);
        setError(null);

        const response = await fetch("/api/account", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(update),
        });

        const data = await response.json().catch(() => null);

        if (!response.ok) {
          throw new Error(data?.error || fallbackError);
        }

        applyAccount(data ?? {});
        return data;
      } catch (err) {
        setError(err instanceof Error ? err.message : fallbackError);
        throw err;
      } finally {
        setSaving(false);
      }
    },
    [applyAccount],
  );

  /** Onboarding: budget and salary day together. */
  const completeOnboarding = useCallback(
    async (budget: number, salary: SalaryDay) => {
      await saveAccount({ monthly_budget: budget, salary_day: salary }, "Unable to save your details");
    },
    [saveAccount],
  );

  const saveMonthlyBudget = useCallback(
    async (budget: number) => {
      await saveAccount({ monthly_budget: budget }, "Unable to save monthly budget");
      return budget;
    },
    [saveAccount],
  );

  const saveSalaryDay = useCallback(
    async (salary: SalaryDay) => {
      await saveAccount({ salary_day: salary }, "Unable to save salary day");
      return salary;
    },
    [saveAccount],
  );

  return {
    completeOnboarding,
    dataSource,
    error,
    loading,
    monthlyBudget,
    onboarded,
    refresh: fetchAccount,
    salaryDay,
    saveMonthlyBudget,
    saveSalaryDay,
    saving,
  };
}

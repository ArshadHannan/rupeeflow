"use client";

import { Wallet } from "lucide-react";
import { FormEvent, useState } from "react";
import { parseSalaryDay, SALARY_DAY_OPTIONS, type SalaryDay } from "../_lib/salary-day";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { Input, Select } from "./ui/input";

type OnboardingFormProps = {
  error: string | null;
  /** Users who signed up before the salary-day question already have a budget. */
  initialBudget?: number | null;
  onSubmit: (monthlyBudget: number, salaryDay: SalaryDay) => Promise<void>;
  saving: boolean;
};

function parseBudgetInput(value: string) {
  return Number(value.replace(/,/g, "").replace(/[^\d.]/g, ""));
}

export function OnboardingForm({ error, initialBudget = null, onSubmit, saving }: OnboardingFormProps) {
  const [budgetInput, setBudgetInput] = useState(initialBudget !== null ? String(initialBudget) : "");
  const [salaryInput, setSalaryInput] = useState("");
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [salaryError, setSalaryError] = useState<string | null>(null);
  const isReturningUser = initialBudget !== null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    const monthlyBudget = parseBudgetInput(budgetInput);
    const salaryDay = parseSalaryDay(salaryInput);
    let valid = true;

    if (!budgetInput.trim()) {
      setBudgetError("Enter your monthly budget to continue.");
      valid = false;
    } else if (!Number.isFinite(monthlyBudget) || monthlyBudget <= 0) {
      setBudgetError("Monthly budget must be greater than zero.");
      valid = false;
    }

    if (salaryDay === null) {
      setSalaryError("Choose when you get paid, or that you don't get a regular salary.");
      valid = false;
    }

    if (!valid || salaryDay === null) return;

    setBudgetError(null);
    setSalaryError(null);
    await onSubmit(monthlyBudget, salaryDay);
  };

  return (
    <main className="app-gradient flex min-h-screen items-center justify-center px-6 py-16">
      <Card className="w-full max-w-md" padding="lg" variant="elevated">
        <CardHeader className="mb-6">
          <div className="flex size-11 items-center justify-center rounded-[var(--radius-md)] bg-primary-soft text-primary">
            <Wallet className="size-5" strokeWidth={1.75} />
          </div>
          <div className="mt-4">
            <CardTitle>{isReturningUser ? "One more detail" : "Set up your account"}</CardTitle>
            <CardDescription>
              {isReturningUser
                ? "Tell us when you usually get paid. Spending often rises after payday, so this makes your spending forecast more accurate."
                : "Tell us your monthly budget and when you usually get paid. We use them to track your budget and to forecast your spending."}
            </CardDescription>
          </div>
        </CardHeader>

        <form className="space-y-5" onSubmit={handleSubmit}>
          <Input
            autoComplete="off"
            error={budgetError ?? undefined}
            hint="Amount in rupees (Rs)"
            inputMode="decimal"
            label="Monthly budget"
            min="1"
            onChange={(event) => {
              setBudgetInput(event.target.value);
              if (budgetError) setBudgetError(null);
            }}
            placeholder="e.g. 50000"
            required
            step="1"
            type="text"
            value={budgetInput}
          />

          <Select
            error={salaryError ?? undefined}
            hint="Used for your spending forecast. You can change it later in your profile."
            label="Salary day"
            onChange={(event) => {
              setSalaryInput(event.target.value);
              if (salaryError) setSalaryError(null);
            }}
            options={SALARY_DAY_OPTIONS}
            placeholder="When do you usually get paid?"
            value={salaryInput}
          />

          {error ? <Alert variant="error">{error}</Alert> : null}

          <Button className="w-full" loading={saving} size="lg" type="submit">
            Continue to dashboard
          </Button>
        </form>
      </Card>
    </main>
  );
}

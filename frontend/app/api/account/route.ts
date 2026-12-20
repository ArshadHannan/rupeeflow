import { NextRequest, NextResponse } from "next/server";
import { getCurrentUser } from "@/lib/auth";
import { isSalaryDay, type SalaryDay } from "@/app/_lib/salary-day";

type FakeAccount = {
  monthly_budget: number | null;
  salary_day: SalaryDay | null;
  onboarded_at: string;
};

const fakeAccounts = new Map<string, FakeAccount>();

function shouldUseFakeData() {
  return process.env.USE_FAKE_DATA === "true";
}

function getBackendBaseUrl() {
  const extractUrl = process.env.RECEIPT_EXTRACTOR_API_URL;
  return extractUrl?.replace(/\/extract-receipt\/?$/, "");
}

function getMissingBackendUrlResponse() {
  return NextResponse.json(
    {
      error:
        "Missing RECEIPT_EXTRACTOR_API_URL. Add it to frontend/.env.local and restart npm run dev.",
    },
    { status: 500 },
  );
}

function getBackendAuthHeaders(
  extraHeaders: Record<string, string> = {},
): Record<string, string> {
  const headers = { ...extraHeaders };
  const secret = process.env.BACKEND_API_SECRET;

  if (secret) {
    headers.Authorization = `Bearer ${secret}`;
  }

  return headers;
}

function getBackendErrorMessage(errorData: unknown, fallback: string) {
  if (!errorData || typeof errorData !== "object") {
    return fallback;
  }

  const data = errorData as { error?: string; detail?: string };
  return data.error ?? data.detail ?? fallback;
}

export async function GET() {
  const user = await getCurrentUser();

  if (!user) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  try {
    if (shouldUseFakeData()) {
      const account = fakeAccounts.get(user.email);

      if (!account) {
        return NextResponse.json({
          exists: false,
          onboarded: false,
          monthly_budget: null,
          salary_day: null,
          data_source: "fake",
        });
      }

      return NextResponse.json({
        exists: true,
        onboarded: account.monthly_budget !== null && account.salary_day !== null,
        monthly_budget: account.monthly_budget,
        salary_day: account.salary_day,
        data_source: "fake",
      });
    }

    const backendBaseUrl = getBackendBaseUrl();

    if (!backendBaseUrl) {
      return getMissingBackendUrlResponse();
    }

    const backendResponse = await fetch(
      `${backendBaseUrl}/account?userEmail=${encodeURIComponent(user.email)}`,
      {
        method: "GET",
        headers: getBackendAuthHeaders({
          "Content-Type": "application/json",
        }),
      },
    );

    if (!backendResponse.ok) {
      const errorData = await backendResponse.json().catch(() => null);

      return NextResponse.json(
        {
          error: getBackendErrorMessage(
            errorData,
            "Failed to fetch account from backend",
          ),
        },
        { status: backendResponse.status },
      );
    }

    const data = await backendResponse.json();

    return NextResponse.json({ ...data, data_source: "backend" });
  } catch (error) {
    console.error("Error fetching account:", error);

    return NextResponse.json(
      { error: "Unable to fetch account from backend." },
      { status: 500 },
    );
  }
}

export async function POST(request: NextRequest) {
  const user = await getCurrentUser();

  if (!user) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  try {
    const body = await request.json();
    // Either field can be saved on its own (profile page); onboarding sends both.
    const hasBudget = body.monthly_budget !== undefined && body.monthly_budget !== null;
    const hasSalaryDay = body.salary_day !== undefined && body.salary_day !== null;
    const monthlyBudget = hasBudget ? Number(body.monthly_budget) : null;
    const salaryDay: SalaryDay | null = hasSalaryDay ? body.salary_day : null;

    if (!hasBudget && !hasSalaryDay) {
      return NextResponse.json({ error: "Nothing to save." }, { status: 400 });
    }

    if (monthlyBudget !== null && (!Number.isFinite(monthlyBudget) || monthlyBudget <= 0)) {
      return NextResponse.json(
        { error: "Monthly budget must be greater than zero." },
        { status: 400 },
      );
    }

    if (hasSalaryDay && !isSalaryDay(salaryDay)) {
      return NextResponse.json({ error: "Choose a valid salary day." }, { status: 400 });
    }

    if (shouldUseFakeData()) {
      const previous = fakeAccounts.get(user.email);
      const account: FakeAccount = {
        monthly_budget: monthlyBudget ?? previous?.monthly_budget ?? null,
        salary_day: salaryDay ?? previous?.salary_day ?? null,
        onboarded_at: previous?.onboarded_at ?? new Date().toISOString(),
      };
      fakeAccounts.set(user.email, account);

      return NextResponse.json({
        saved: true,
        onboarded: account.monthly_budget !== null && account.salary_day !== null,
        monthly_budget: account.monthly_budget,
        salary_day: account.salary_day,
        data_source: "fake",
      });
    }

    const backendBaseUrl = getBackendBaseUrl();

    if (!backendBaseUrl) {
      return getMissingBackendUrlResponse();
    }

    const backendResponse = await fetch(`${backendBaseUrl}/account`, {
      method: "POST",
      headers: getBackendAuthHeaders({
        "Content-Type": "application/json",
      }),
      body: JSON.stringify({
        userEmail: user.email,
        ...(monthlyBudget !== null ? { monthly_budget: monthlyBudget } : {}),
        ...(salaryDay !== null ? { salary_day: salaryDay } : {}),
      }),
    });

    const data = await backendResponse.json().catch(() => null);

    if (!backendResponse.ok) {
      return NextResponse.json(
        {
          error: getBackendErrorMessage(data, "Unable to save account."),
        },
        { status: backendResponse.status },
      );
    }

    return NextResponse.json(data);
  } catch (error) {
    console.error("Error saving account:", error);

    return NextResponse.json(
      { error: "Unable to save account." },
      { status: 500 },
    );
  }
}

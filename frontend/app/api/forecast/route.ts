import { NextResponse } from "next/server";
import { getCurrentUser } from "@/lib/auth";

function shouldUseFakeData() {
  return process.env.USE_FAKE_DATA === "true";
}

function getBackendBaseUrl() {
  const extractUrl = process.env.RECEIPT_EXTRACTOR_API_URL;
  return extractUrl?.replace(/\/extract-receipt\/?$/, "");
}

function getBackendAuthHeaders(): Record<string, string> {
  const secret = process.env.BACKEND_API_SECRET;
  return secret ? { Authorization: `Bearer ${secret}` } : {};
}

function buildFakeForecast() {
  const now = new Date();
  const months = Array.from({ length: 12 }, (_, i) => {
    const date = new Date(now.getFullYear(), now.getMonth() + i + 1, 1);
    const p50 = Math.round(45000 + 6000 * Math.sin((i / 12) * 2 * Math.PI));
    return {
      month: `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`,
      p10: Math.round(p50 * 0.8),
      p50,
      p90: Math.round(p50 * 1.2),
    };
  });
  const sum = (key: "p10" | "p50" | "p90") =>
    months.reduce((total, month) => total + month[key], 0);
  const daily = Array.from({ length: 100 }, (_, i) => {
    const date = new Date(now.getFullYear(), now.getMonth(), now.getDate() + i + 1);
    const key = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
    return { date: key, p50: 1500 };
  });

  return {
    status: "ok",
    model: "baseline",
    fallback_reason: "demo data",
    history_days: 90,
    history_total: 135000,
    min_history_days: 28,
    months,
    annual: { p10: sum("p10"), p50: sum("p50"), p90: sum("p90") },
    daily,
    data_source: "fake",
  };
}

export async function GET() {
  const user = await getCurrentUser();

  if (!user) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  if (shouldUseFakeData()) {
    return NextResponse.json(buildFakeForecast());
  }

  const backendBaseUrl = getBackendBaseUrl();

  if (!backendBaseUrl) {
    return NextResponse.json(
      {
        error:
          "Missing RECEIPT_EXTRACTOR_API_URL. Add it to frontend/.env.local and restart npm run dev.",
      },
      { status: 500 },
    );
  }

  try {
    const backendResponse = await fetch(
      `${backendBaseUrl}/forecast?userEmail=${encodeURIComponent(user.email)}`,
      { headers: getBackendAuthHeaders(), cache: "no-store" },
    );
    const data = await backendResponse.json().catch(() => null);

    if (!backendResponse.ok) {
      return NextResponse.json(
        { error: data?.error ?? data?.detail ?? "Failed to load forecast" },
        { status: backendResponse.status },
      );
    }

    return NextResponse.json({ ...data, data_source: "backend" });
  } catch (error) {
    console.error("Error fetching forecast:", error);
    return NextResponse.json(
      { error: "Unable to load forecast from backend." },
      { status: 500 },
    );
  }
}

import { after, NextRequest, NextResponse } from "next/server";
import { getCurrentUser } from "@/lib/auth";
import fakeExtractedReceiptData from "@/fake-data/extracted-receipt.json";

// The scan runs in `after()` once the response is sent, and is bounded by this
// route's max duration. Backend OCR times out at 120 s.
export const maxDuration = 300;

function getBackendBaseUrl() {
  return process.env.RECEIPT_EXTRACTOR_API_URL?.replace(
    /\/extract-receipt\/?$/,
    "",
  );
}

function getBackendAuthHeaders(): Record<string, string> {
  const secret = process.env.BACKEND_API_SECRET;
  return secret ? { Authorization: `Bearer ${secret}` } : {};
}

/**
 * Starts a background receipt import.
 * Responds right away with a job id; the job appears in pending receipts as
 * "processing" and turns into "pending" (ready for review) or "failed".
 */
export async function POST(request: NextRequest) {
  const user = await getCurrentUser();

  if (!user) {
    return NextResponse.json({ error: "Unauthorized" }, { status: 401 });
  }

  const incomingFormData = await request.formData();
  const files = incomingFormData
    .getAll("files")
    .filter((file): file is File => file instanceof File);

  if (files.length !== 1) {
    return NextResponse.json(
      { error: "Upload one receipt file." },
      { status: 400 },
    );
  }

  // Fake-data mode has no backend: return the sample receipt immediately.
  if (process.env.USE_FAKE_DATA === "true") {
    return NextResponse.json({
      status: "pending",
      extractedReceipt: fakeExtractedReceiptData,
    });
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

  const file = files[0];
  const createFormData = new FormData();
  createFormData.set("userEmail", user.email);
  createFormData.set("fileName", file.name || "receipt");
  createFormData.set("mimeType", file.type);

  let jobId: string;

  try {
    const createResponse = await fetch(`${backendBaseUrl}/receipt-jobs`, {
      method: "POST",
      headers: getBackendAuthHeaders(),
      body: createFormData,
    });
    const data = await createResponse.json().catch(() => null);

    if (!createResponse.ok || !data?.jobId) {
      return NextResponse.json(
        { error: data?.error ?? data?.detail ?? "Unable to start receipt import." },
        { status: createResponse.ok ? 500 : createResponse.status },
      );
    }

    jobId = data.jobId;
  } catch (error) {
    console.error("Error starting receipt import:", error);
    return NextResponse.json(
      { error: "Unable to start receipt import." },
      { status: 500 },
    );
  }

  // Read the file now: the request body is not available after the response.
  const fileBytes = await file.arrayBuffer();
  const fileName = file.name || "receipt";
  const fileType = file.type;

  after(async () => {
    const processFormData = new FormData();
    processFormData.set("userEmail", user.email);
    processFormData.append(
      "file",
      new Blob([fileBytes], { type: fileType }),
      fileName,
    );

    try {
      const response = await fetch(
        `${backendBaseUrl}/receipt-jobs/${encodeURIComponent(jobId)}/process`,
        {
          method: "POST",
          headers: getBackendAuthHeaders(),
          body: processFormData,
        },
      );

      if (!response.ok) {
        console.error(
          `Receipt job ${jobId} failed:`,
          response.status,
          await response.text().catch(() => ""),
        );
      }
    } catch (error) {
      // The backend marks jobs stuck in "processing" as failed after a while.
      console.error(`Receipt job ${jobId} request failed:`, error);
    }
  });

  return NextResponse.json({ jobId, status: "processing" }, { status: 202 });
}

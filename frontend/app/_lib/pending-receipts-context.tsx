"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { toast } from "sonner";
import type { ReceiptItem, ReceiptTotals } from "./receipt-form-utils";

export type ExtractedReceipt = {
  storeName: string;
  items: ReceiptItem[];
  totals: ReceiptTotals;
  /** YYYY-MM-DD read from the receipt, if found. */
  date?: string;
};

export type PendingReceiptStatus = "processing" | "pending" | "failed";

export type PendingReceipt = {
  id: string;
  /** "email" for forwarded receipts, "upload" for background imports. */
  source?: "email" | "upload";
  status: PendingReceiptStatus;
  created_at: string;
  from_email?: string;
  subject?: string;
  file_name?: string;
  error?: string;
  extracted_data?: ExtractedReceipt;
  /** Set when details could not be (fully) extracted, e.g. an email with no receipt in it. */
  extraction_note?: string;
};

/** Result of starting an import: a background job, or (fake-data mode) the receipt itself. */
export type StartImportResult =
  | { jobId: string }
  | { extractedReceipt: ExtractedReceipt };

type PendingReceiptsContextValue = {
  pendingReceipts: PendingReceipt[];
  loading: boolean;
  refresh: () => Promise<void>;
  dismiss: (id: string) => Promise<void>;
  startImport: (file: File) => Promise<StartImportResult>;
  /**
   * Get called when a background import finishes (ready or failed).
   * A watched job gets no toast. Returns an unsubscribe function.
   */
  watchJob: (id: string, onFinish: JobListener) => () => void;
  isOpen: boolean;
  /** Receipt to open straight into review when the modal opens. */
  initialSelectedId: string | null;
  open: (receiptId?: string) => void;
  close: () => void;
};

type JobListener = (receipt: PendingReceipt) => void;

const POLL_INTERVAL_MS = 3000;

const PendingReceiptsContext = createContext<PendingReceiptsContextValue | null>(null);

export function PendingReceiptsProvider({ children }: { children: ReactNode }) {
  const [pendingReceipts, setPendingReceipts] = useState<PendingReceipt[]>([]);
  const [loading, setLoading] = useState(false);
  const [isOpen, setIsOpen] = useState(false);
  const [initialSelectedId, setInitialSelectedId] = useState<string | null>(null);
  const jobListenersRef = useRef<Map<string, JobListener>>(new Map());
  const previousStatusesRef = useRef<Map<string, PendingReceiptStatus>>(new Map());

  const refresh = useCallback(async () => {
    try {
      setLoading(true);
      const res = await fetch("/api/pending-receipts");
      if (!res.ok) return;
      const data = await res.json();
      setPendingReceipts(data.pending_receipts ?? []);
    } catch {
      // silent — non-critical background poll
    } finally {
      setLoading(false);
    }
  }, []);

  const open = useCallback((receiptId?: string) => {
    setInitialSelectedId(receiptId ?? null);
    setIsOpen(true);
  }, []);

  const close = useCallback(() => {
    setInitialSelectedId(null);
    setIsOpen(false);
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // Poll while any import is still running.
  const hasProcessing = pendingReceipts.some((r) => r.status === "processing");

  useEffect(() => {
    if (!hasProcessing) return;
    const interval = setInterval(refresh, POLL_INTERVAL_MS);
    return () => clearInterval(interval);
  }, [hasProcessing, refresh]);

  // When a background import finishes, tell whoever is watching it (the
  // import modal), otherwise show a notification toast.
  useEffect(() => {
    const previousStatuses = previousStatusesRef.current;

    for (const receipt of pendingReceipts) {
      const wasProcessing = previousStatuses.get(receipt.id) === "processing";
      if (!wasProcessing || receipt.status === "processing") continue;

      const listener = jobListenersRef.current.get(receipt.id);
      if (listener) {
        jobListenersRef.current.delete(receipt.id);
        listener(receipt);
      } else if (receipt.status === "pending") {
        toast.success("Receipt ready for review", {
          description: receipt.file_name,
          action: { label: "Review", onClick: () => open(receipt.id) },
        });
      } else {
        toast.error("Receipt import failed", {
          description: receipt.error ?? receipt.file_name,
        });
      }
    }

    previousStatusesRef.current = new Map(
      pendingReceipts.map((r) => [r.id, r.status]),
    );
  }, [pendingReceipts, open]);

  const dismiss = useCallback(async (id: string) => {
    await fetch(`/api/pending-receipts?id=${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    setPendingReceipts((prev) => prev.filter((r) => r.id !== id));
  }, []);

  const startImport = useCallback(
    async (file: File): Promise<StartImportResult> => {
      const formData = new FormData();
      formData.append("files", file, file.name);

      const response = await fetch("/api/receipts/jobs", {
        method: "POST",
        body: formData,
      });
      const data = await response.json().catch(() => null);

      if (!response.ok) {
        throw new Error(data?.error ?? "Receipt import failed.");
      }

      if (data?.extractedReceipt) {
        return { extractedReceipt: data.extractedReceipt as ExtractedReceipt };
      }

      const jobId = data.jobId as string;

      // Show the job right away; polling picks up its progress.
      setPendingReceipts((prev) => [
        {
          id: jobId,
          source: "upload",
          status: "processing",
          file_name: file.name,
          created_at: new Date().toISOString(),
        },
        ...prev.filter((r) => r.id !== jobId),
      ]);

      return { jobId };
    },
    [],
  );

  const watchJob = useCallback((id: string, onFinish: JobListener) => {
    jobListenersRef.current.set(id, onFinish);
    return () => {
      if (jobListenersRef.current.get(id) === onFinish) {
        jobListenersRef.current.delete(id);
      }
    };
  }, []);

  return (
    <PendingReceiptsContext.Provider
      value={{
        pendingReceipts,
        loading,
        refresh,
        dismiss,
        startImport,
        watchJob,
        isOpen,
        initialSelectedId,
        open,
        close,
      }}
    >
      {children}
    </PendingReceiptsContext.Provider>
  );
}

export function usePendingReceipts() {
  const ctx = useContext(PendingReceiptsContext);
  if (!ctx) throw new Error("usePendingReceipts must be used inside PendingReceiptsProvider");
  return ctx;
}

"use client";

import { ChangeEvent, DragEvent, useRef, useState } from "react";
import { FileText, Upload } from "lucide-react";
import { toast } from "sonner";
import fakeExtractedReceipt from "@/fake-data/extracted-receipt.json";
import { useReceiptsRefresh } from "../_lib/receipts-refresh-context";
import { useReceiptImport } from "../_lib/receipt-import-context";
import {
  usePendingReceipts,
  type ExtractedReceipt,
} from "../_lib/pending-receipts-context";
import {
  formatAmountInput,
  getTodayPickerDate,
  normalizeAmountInput,
  saveReceipt,
} from "../_lib/receipt-form-utils";
import { useReceiptForm } from "../_lib/use-receipt-form";
import ReceiptDetailsForm from "./receipt-details-form";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Modal } from "./ui/modal";
import { Badge } from "./ui/badge";

type ReceiptFile = {
  file: File;
  id: string;
  name: string;
  size: number;
  type: string;
};

/** Use the receipt's date only if it is a valid YYYY-MM-DD that is not in the future. */
function getExtractedReceiptDate(date: string | undefined): string | undefined {
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) {
    return undefined;
  }
  return date <= getTodayPickerDate() ? date : undefined;
}

const acceptedFileTypes = [
  "application/pdf",
  "image/jpeg",
  "image/png",
  "image/webp",
];
const defaultExtractedTotals = fakeExtractedReceipt.totals;

export default function ReceiptImportModal() {
  const { isOpen, close: closeImport } = useReceiptImport();
  const { refreshReceipts } = useReceiptsRefresh();
  const form = useReceiptForm();
  const [isDragging, setIsDragging] = useState(false);
  const {
    pendingReceipts,
    startImport,
    dismiss,
    watchJob,
  } = usePendingReceipts();
  const [isStarting, setIsStarting] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [files, setFiles] = useState<ReceiptFile[]>([]);
  const [extractError, setExtractError] = useState("");
  const [hasExtractedData, setHasExtractedData] = useState(false);
  /** Background import job this modal is waiting on. */
  const [jobId, setJobId] = useState<string | null>(null);
  const job = jobId ? pendingReceipts.find((r) => r.id === jobId) : undefined;
  const isImporting = isStarting || job?.status === "processing";
  const shouldRefreshOnCloseRef = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const stopWatchingRef = useRef<(() => void) | null>(null);

  function addFiles(fileList: FileList | File[]) {
    const nextFiles: ReceiptFile[] = Array.from(fileList)
      .filter((file) => acceptedFileTypes.includes(file.type))
      .slice(0, 1)
      .map((file) => ({
        file,
        id: `${file.name}-${file.size}-${file.lastModified}`,
        name: file.name,
        size: file.size,
        type: file.type || "Unknown",
      }));

    setFiles(nextFiles);
    return nextFiles;
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragging(false);
    const addedFiles = addFiles(event.dataTransfer.files);

    if (addedFiles.length > 0) {
      void importReceipts(addedFiles);
    }
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    if (event.target.files) {
      const addedFiles = addFiles(event.target.files);

      if (addedFiles.length > 0) {
        void importReceipts(addedFiles);
      }
    }
  }

  function removeFile(fileId: string) {
    setFiles((currentFiles) =>
      currentFiles.filter((file) => file.id !== fileId),
    );
    form.reset();
    setHasExtractedData(false);
  }

  function resetForm() {
    setFiles([]);
    setExtractError("");
    setJobId(null);
    stopWatchingRef.current?.();
    stopWatchingRef.current = null;
    form.reset();
    setHasExtractedData(false);
    setIsDragging(false);
    if (inputRef.current) {
      inputRef.current.value = "";
    }
  }

  function closeModal() {
    if (isImporting) {
      toast.info("Import continues in the background", {
        description: "You'll be notified when it's ready to review.",
      });
    }

    if (shouldRefreshOnCloseRef.current) {
      refreshReceipts();
      shouldRefreshOnCloseRef.current = false;
    }

    resetForm();
    closeImport();
  }

  function loadExtractedReceipt(extractedReceipt: ExtractedReceipt) {
    const normalizedReceipt = normalizeExtractedReceipt(extractedReceipt);

    form.loadForm({
      storeName: normalizedReceipt.storeName,
      items: normalizedReceipt.items,
      totals: normalizedReceipt.totals,
      receiptDate: getExtractedReceiptDate(extractedReceipt.date),
    });
    setHasExtractedData(true);
  }

  async function importReceipts(receiptFiles = files) {
    const receiptFile = receiptFiles[0];
    if (!receiptFile) return;

    setIsStarting(true);
    setExtractError("");
    form.reset();
    setHasExtractedData(false);

    try {
      const result = await startImport(receiptFile.file);

      if ("extractedReceipt" in result) {
        loadExtractedReceipt(result.extractedReceipt ?? fakeExtractedReceipt);
        toast.success("Receipt imported. Review the extracted details below.");
      } else {
        setJobId(result.jobId);
        stopWatchingRef.current = watchJob(result.jobId, (receipt) => {
          stopWatchingRef.current = null;

          if (receipt.status === "pending" && receipt.extracted_data) {
            loadExtractedReceipt(receipt.extracted_data);
            toast.success("Receipt imported. Review the extracted details below.");
          } else {
            setExtractError(receipt.error ?? "Receipt extraction failed.");
            setJobId(null);
            // The error is shown here, so it doesn't need to stay in notifications.
            void dismiss(receipt.id);
          }
        });
      }
    } catch (error) {
      setExtractError(
        error instanceof Error ? error.message : "Receipt extraction failed.",
      );
    } finally {
      setIsStarting(false);
    }
  }

  async function handleSaveReceipt() {
    const { isValid, errors, payload } = form.getSavePayload();

    if (!isValid) {
      setExtractError(
        errors.form ?? "Fix the highlighted fields before saving.",
      );
      return;
    }

    setIsSaving(true);
    setExtractError("");

    try {
      await saveReceipt(payload);
      if (jobId) {
        await dismiss(jobId).catch(() => undefined);
      }
      shouldRefreshOnCloseRef.current = true;
      toast.success("Receipt saved");
      closeModal();
    } catch (error) {
      setExtractError(
        error instanceof Error ? error.message : "Unable to save receipt.",
      );
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <Modal
      description={
        hasExtractedData
          ? "Review and edit the extracted values before saving."
          : "Upload a receipt photo or PDF to extract expense details."
      }
      eyebrow="Receipt import"
      footer={
        <>
          <Button onClick={closeModal} variant="ghost">
            {hasExtractedData ? "Close" : "Cancel"}
          </Button>
          <Button
            disabled={
              isImporting || isSaving || (!hasExtractedData && files.length === 0)
            }
            loading={isImporting || isSaving}
            onClick={() =>
              hasExtractedData ? void handleSaveReceipt() : void importReceipts()
            }
          >
            {isImporting
              ? "Importing..."
              : isSaving
                ? "Saving..."
                : hasExtractedData
                  ? "Save receipt"
                  : "Import receipt"}
          </Button>
        </>
      }
      onClose={closeModal}
      open={isOpen}
      overlay={
        isImporting ? (
          <div className="flex max-w-xs flex-col items-center px-6 text-center">
            <div className="size-10 animate-spin rounded-full border-2 border-border border-t-primary" />
            <p className="mt-4 text-base font-semibold text-text-primary">
              Importing receipt…
            </p>
            <p className="mt-1.5 text-sm leading-relaxed text-text-secondary">
              This can take up to a minute. You can close this window — it
              keeps running and shows up in notifications when it&apos;s ready.
            </p>
            <Button className="mt-5" onClick={closeModal} size="sm" variant="outline">
              Continue in background
            </Button>
          </div>
        ) : undefined
      }
      size="lg"
      title={hasExtractedData ? "Review extracted receipt" : "Import receipt"}
    >
      <div className="space-y-5">
        {!hasExtractedData ? (
          <>
            <div
              className={`flex min-h-44 flex-col items-center justify-center rounded-[var(--radius-lg)] border-2 border-dashed px-6 py-10 text-center transition-all duration-200 ${
                isDragging
                  ? "border-primary bg-primary-soft/50"
                  : "border-border bg-surface-muted/30 hover:border-primary/30 hover:bg-surface-muted/50"
              }`}
              onDragLeave={() => setIsDragging(false)}
              onDragOver={(event) => {
                event.preventDefault();
                setIsDragging(true);
              }}
              onDrop={handleDrop}
            >
              <div className="flex size-12 items-center justify-center rounded-full bg-primary-soft text-primary">
                <Upload className="size-5" strokeWidth={1.75} />
              </div>
              <p className="mt-4 text-sm font-medium text-text-primary">
                Drag and drop a receipt
              </p>
              <p className="mt-1.5 max-w-xs text-xs leading-relaxed text-text-tertiary">
                PDF, JPEG, PNG, or WebP. One file at a time.
              </p>
              <Button
                className="mt-5"
                onClick={() => inputRef.current?.click()}
                size="sm"
                variant="outline"
              >
                Choose file
              </Button>
              <input
                accept="application/pdf,image/jpeg,image/png,image/webp"
                className="hidden"
                onChange={handleFileChange}
                ref={inputRef}
                type="file"
              />
            </div>
          </>
        ) : null}

        {files.length > 0 ? (
          <div className="overflow-hidden rounded-[var(--radius-lg)] border border-border">
            <div className="border-b border-border bg-surface-muted/50 px-4 py-2.5">
              <p className="text-xs font-medium uppercase tracking-wider text-text-tertiary">
                Selected file
              </p>
            </div>
            {files.map((file) => (
              <div
                className="flex items-center justify-between gap-4 px-4 py-3"
                key={file.id}
              >
                <div className="flex min-w-0 items-center gap-3">
                  <div className="flex size-9 shrink-0 items-center justify-center rounded-[var(--radius-md)] bg-primary-soft text-primary">
                    <FileText className="size-4" />
                  </div>
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">{file.name}</p>
                    <p className="text-xs text-text-tertiary">
                      {formatFileSize(file.size)}
                    </p>
                  </div>
                </div>
                <Button
                  onClick={() => removeFile(file.id)}
                  size="sm"
                  variant="ghost"
                >
                  Remove
                </Button>
              </div>
            ))}
          </div>
        ) : null}

        {extractError ? <Alert variant="error">{extractError}</Alert> : null}

        {hasExtractedData ? (
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <p className="text-sm font-medium text-text-primary">
                Extracted details
              </p>
              <Badge variant="primary">Editable</Badge>
            </div>

            <ReceiptDetailsForm
              errors={form.errors}
              finalTotal={form.finalTotal}
              items={form.items}
              onAddItem={form.addItem}
              onReceiptDateChange={form.setReceiptDate}
              onRemoveItem={form.removeItem}
              onRowBlur={form.handleRowBlur}
              onStoreNameChange={form.setStoreName}
              onUpdateItem={form.updateItem}
              onUpdateTotal={form.updateTotal}
              receiptDate={form.receiptDate}
              showErrors={form.showErrors}
              storeName={form.storeName}
              subtotal={form.subtotal}
              totals={form.totals}
            />
          </div>
        ) : null}
      </div>
    </Modal>
  );
}

function formatFileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function normalizeExtractedReceipt(receipt: ExtractedReceipt): ExtractedReceipt {
  const fallbackReceipt = fakeExtractedReceipt;

  return {
    storeName: receipt.storeName ?? fallbackReceipt.storeName,
    items: (receipt.items ?? fallbackReceipt.items).map((item) => ({
      ...item,
      amount: normalizeAmountInput(item.amount),
      quantity: normalizeAmountInput(item.quantity),
    })),
    totals: {
      ...defaultExtractedTotals,
      ...(receipt.totals ?? fallbackReceipt.totals),
      discount: normalizeAmountInput(
        receipt.totals?.discount ?? fallbackReceipt.totals.discount,
      ),
      tax: normalizeAmountInput(
        receipt.totals?.tax ?? fallbackReceipt.totals.tax,
      ),
      serviceCharge: normalizeAmountInput(
        receipt.totals?.serviceCharge ?? fallbackReceipt.totals.serviceCharge,
      ),
      deliveryFee: normalizeAmountInput(
        receipt.totals?.deliveryFee ?? fallbackReceipt.totals.deliveryFee,
      ),
      subtotal: formatAmountInput(
        (receipt.items ?? fallbackReceipt.items).reduce(
          (total, item) =>
            total +
            Number(item.amount.replace(/,/g, "").replace(/[^\d.-]/g, "") || 0),
          0,
        ),
      ),
      total: "",
    },
  };
}

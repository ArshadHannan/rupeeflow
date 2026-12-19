"use client";

import { useState } from "react";
import { AlertCircle, ArrowLeft, Mail, Trash2, Upload } from "lucide-react";
import {
  usePendingReceipts,
  type PendingReceipt,
} from "../_lib/pending-receipts-context";
import { useReceiptsRefresh } from "../_lib/receipts-refresh-context";
import { useReceiptForm } from "../_lib/use-receipt-form";
import { getTodayPickerDate, saveReceipt } from "../_lib/receipt-form-utils";
import ReceiptDetailsForm from "./receipt-details-form";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Modal } from "./ui/modal";

export default function PendingReceiptsModal() {
  const { pendingReceipts, isOpen, initialSelectedId, close, dismiss } =
    usePendingReceipts();
  const { refreshReceipts } = useReceiptsRefresh();
  const form = useReceiptForm();

  const [selected, setSelected] = useState<PendingReceipt | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  function handleSelect(receipt: PendingReceipt) {
    if (receipt.status !== "pending" || !receipt.extracted_data) return;

    form.loadForm({
      storeName: receipt.extracted_data.storeName,
      items: receipt.extracted_data.items,
      totals: receipt.extracted_data.totals,
      receiptDate: getReceiptDate(receipt.extracted_data.date),
    });
    setSaveError(null);
    setSelected(receipt);
  }

  // Opened for a specific receipt (e.g. "Review" on a notification toast):
  // go straight to its review form, once per open.
  const [openedForId, setOpenedForId] = useState<string | null>(null);
  if (isOpen && initialSelectedId && initialSelectedId !== openedForId) {
    setOpenedForId(initialSelectedId);
    const receipt = pendingReceipts.find((r) => r.id === initialSelectedId);
    if (receipt) handleSelect(receipt);
  }
  if (!isOpen && openedForId) {
    setOpenedForId(null);
  }

  function handleBack() {
    setSelected(null);
    setSaveError(null);
    form.reset();
  }

  async function handleSave() {
    if (!selected) return;
    const { isValid, payload } = form.getSavePayload();
    if (!isValid) return;

    try {
      setIsSaving(true);
      setSaveError(null);
      await saveReceipt(payload);
      await dismiss(selected.id);
      refreshReceipts();
      setSelected(null);
      form.reset();
      if (pendingReceipts.length <= 1) close();
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Failed to save receipt.");
    } finally {
      setIsSaving(false);
    }
  }

  async function handleDismiss(receipt: PendingReceipt) {
    await dismiss(receipt.id);
    if (selected?.id === receipt.id) {
      setSelected(null);
      form.reset();
    }
    if (pendingReceipts.length <= 1) close();
  }

  function handleClose() {
    setSelected(null);
    setSaveError(null);
    form.reset();
    close();
  }

  if (selected) {
    return (
      <Modal
        description={
          selected.source === "upload"
            ? `Uploaded ${selected.file_name ?? "receipt"}`
            : `From ${selected.from_email}`
        }
        eyebrow={selected.source === "upload" ? "Imported receipt" : "Email receipt"}
        footer={
          <>
            <Button
              onClick={() => handleDismiss(selected)}
              size="md"
              variant="destructive"
            >
              Dismiss
            </Button>
            <Button onClick={handleBack} size="md" variant="ghost">
              <ArrowLeft className="mr-1.5 size-3.5" />
              Back
            </Button>
            <Button loading={isSaving} onClick={handleSave} size="md">
              Save receipt
            </Button>
          </>
        }
        onClose={handleClose}
        open={isOpen}
        size="lg"
        title={
          selected.source === "upload"
            ? selected.extracted_data?.storeName || "Receipt"
            : selected.subject || "Receipt"
        }
      >
        {saveError ? (
          <Alert className="mb-4" variant="error">
            {saveError}
          </Alert>
        ) : null}
        {selected.extraction_note ? (
          <Alert className="mb-4" variant="info">
            {selected.extraction_note}
          </Alert>
        ) : null}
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
      </Modal>
    );
  }

  return (
    <Modal
      description={
        pendingReceipts.length > 0
          ? `${pendingReceipts.length} receipt${pendingReceipts.length !== 1 ? "s" : ""} importing or waiting for review.`
          : undefined
      }
      eyebrow="Notifications"
      onClose={handleClose}
      open={isOpen}
      size="sm"
      title="Pending review"
    >
      {pendingReceipts.length === 0 ? (
        <p className="py-8 text-center text-sm text-text-tertiary">
          No pending receipts.
        </p>
      ) : (
        <div className="space-y-2">
          {pendingReceipts.map((receipt) => (
            <PendingReceiptRow
              key={receipt.id}
              onDismiss={() => handleDismiss(receipt)}
              onSelect={() => handleSelect(receipt)}
              receipt={receipt}
            />
          ))}
        </div>
      )}
      <p className="mt-4 text-center text-xs text-text-tertiary">
        Pending receipts are cleared automatically after 30 days.
      </p>
    </Modal>
  );
}

/** Use the receipt's date only if it is a valid YYYY-MM-DD that is not in the future. */
function getReceiptDate(date: string | undefined): string | undefined {
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return undefined;
  return date <= getTodayPickerDate() ? date : undefined;
}

function PendingReceiptRow({
  receipt,
  onSelect,
  onDismiss,
}: {
  receipt: PendingReceipt;
  onSelect: () => void;
  onDismiss: () => void;
}) {
  const isUpload = receipt.source === "upload";
  const isProcessing = receipt.status === "processing";
  const isFailed = receipt.status === "failed";

  const title = isUpload
    ? isProcessing
      ? "Importing receipt…"
      : isFailed
        ? "Import failed"
        : receipt.extracted_data?.storeName || "Receipt ready for review"
    : receipt.subject || "No subject";

  const subtitle = isFailed
    ? receipt.error ?? (isUpload ? receipt.file_name : receipt.from_email)
    : isUpload
      ? receipt.file_name
      : receipt.from_email;

  return (
    <div
      className={`flex items-center gap-3 rounded-[var(--radius-md)] border p-3 transition ${
        isFailed
          ? "border-destructive/30"
          : "border-border hover:border-primary/30 hover:bg-surface-muted/50"
      }`}
    >
      <div
        className={`grid size-8 shrink-0 place-items-center rounded-full ${
          isFailed
            ? "bg-destructive-soft text-destructive"
            : "bg-primary-soft text-primary"
        }`}
      >
        {isProcessing ? (
          <span className="size-4 animate-spin rounded-full border-2 border-current border-t-transparent" />
        ) : isFailed ? (
          <AlertCircle className="size-4" />
        ) : isUpload ? (
          <Upload className="size-4" />
        ) : (
          <Mail className="size-4" />
        )}
      </div>

      <button
        className="min-w-0 flex-1 text-left disabled:cursor-default"
        disabled={receipt.status !== "pending"}
        onClick={onSelect}
        type="button"
      >
        <p className="truncate text-sm font-medium">{title}</p>
        <p className="truncate text-xs text-text-tertiary">
          {subtitle}
          {subtitle ? " · " : ""}
          {new Date(receipt.created_at).toLocaleDateString()}
        </p>
      </button>

      {isProcessing ? null : (
        <button
          aria-label="Dismiss"
          className="grid size-7 place-items-center rounded-[var(--radius-sm)] text-text-tertiary transition hover:bg-destructive-soft hover:text-destructive"
          onClick={onDismiss}
          type="button"
        >
          <Trash2 className="size-3.5" />
        </button>
      )}
    </div>
  );
}

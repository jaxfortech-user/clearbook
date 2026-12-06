/** Suggest settlement direction only when the payment channel is known. */
export function paymentDocumentSide(documentType: string, paymentMethod: unknown): string {
  const type = documentType.toLowerCase().trim().replace(/[\s-]+/g, "_");
  const method = typeof paymentMethod === "string" ? paymentMethod.toLowerCase().trim().replace(/[\s-]+/g, "_") : "";
  if (type === "cash_payment") return "cash_payment_voucher";
  if (!["payment", "payment_voucher"].includes(type)) return "";
  if (method === "cash") return "cash_payment_voucher";
  if (["bank", "bank_transfer", "bank_transfer/cheque", "cheque", "check", "card"].includes(method)) return "our_payment_voucher";
  return "";
}

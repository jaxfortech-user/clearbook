"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";

type FilesBody = { party_csv: string; items: unknown[] };
type Review = {
  company: string; company_guid: string; review_key: string;
  groups: string[]; units: string[]; existing_items: string[]; existing_parties: string[];
  rows: { name: string; kind: string; trn: string | null; email: string | null; phone: string | null;
    city: string; address: string; country: string; credit_days: number; maintain_billwise: boolean }[];
  items: { name: string; unit: string; parent_group: string; decimal_places: number; batchwise: boolean }[];
};
type Job = { id: string; state: string; progress: { party_import?: { count: number }; error?: string } };
type Props = {
  busy: boolean;
  request: (path: string, body: unknown) => Promise<unknown>;
  perform: (action: () => Promise<void>) => Promise<void>;
  load: () => Promise<unknown>;
};

export function MasterImport({ busy, request, perform, load }: Props) {
  const [review, setReview] = useState<{ plan: Review; body: FilesBody }>();
  const [status, setStatus] = useState("");
  const path = "/master-import";

  async function preview(files: File[]) {
    setReview(undefined);
    setStatus("");
    const csv = files.find(f => /\.csv$/i.test(f.name));
    const json = files.find(f => /\.json$/i.test(f.name));
    if (files.length !== 2 || !csv || !json) throw new Error("Select the party CSV and stock JSON together.");
    if (files.some(f => f.size > 2_000_000)) throw new Error("Each file must be 2 MB or smaller.");
    const decode = async (f: File) => new TextDecoder("utf-8", { fatal: true }).decode(await f.arrayBuffer());
    const items = JSON.parse(await decode(json));
    if (!Array.isArray(items)) throw new Error("The inventory JSON must contain a list of stock items.");
    const body = { party_csv: await decode(csv), items };
    setStatus("Checking the files against live Tally masters…");
    try {
      const plan = await request(path, body) as Review;
      setReview({ plan, body });
    } finally { setStatus(""); }
  }

  async function approve() {
    if (!review) return;
    const { body, plan } = review;
    setStatus("Checking the approved company and files again…");
    setReview(undefined);
    try {
      let job = await request(path, { ...body, review_key: plan.review_key }) as Job;
      while (job.state === "pending") {
        const count = job.progress.party_import?.count ?? 0;
        setStatus(count < plan.rows.length
          ? "Verified " + count + " of " + plan.rows.length + " parties. Checking " + plan.rows[count].name + "…"
          : "All parties verified. Checking stock groups, units and items…");
        job = await request("/jobs/" + job.id + "/resume", {}) as Job;
      }
      if (job.state !== "verified") throw new Error(job.progress.error || "Review the saved setup before resuming.");
      setStatus("Verified " + plan.rows.length + " parties and " + plan.items.length + " stock items in " + plan.company + ".");
    } catch (error) {
      setStatus("Setup stopped. Check Setup history below for a saved operation before selecting the files again.");
      throw error;
    } finally { await load(); }
  }

  const plan = review?.plan;
  return <section aria-label="Combined master import" className="my-4 overflow-hidden rounded-xl border border-blue-200">
    <div className="bg-[#19274c] px-5 py-4 font-semibold text-white">
      <span className="border-l-4 border-[#efb94e] pl-3">Import parties and inventory together</span>
    </div>
    <div className="space-y-3 bg-blue-50/50 p-5">
      <p>Select the customer and supplier CSV and the stock JSON together. Review once, then keep this page open while Tally verifies each master.</p>
      <input type="file" multiple accept=".csv,.json" disabled={busy} aria-label="Party CSV and stock JSON"
        onChange={event => {
          const files = Array.from(event.target.files || []);
          event.target.value = "";
          if (files.length) void perform(() => preview(files));
        }} />
      {status && <p role="status">{status}</p>}
      {plan && <>
        <strong>{plan.company}</strong> · {plan.company_guid}
        <p>{plan.rows.filter(r => r.kind === "customer").length} customers · {plan.rows.filter(r => r.kind === "supplier").length} suppliers · {plan.items.length} stock items</p>
        <p>New stock groups under Primary · {plan.groups.join(", ") || "None"}<br />
          New units · {plan.units.join(", ") || "None"}</p>
        <div className="max-h-80 overflow-auto rounded-lg border bg-white text-sm">
          <table className="w-full text-left">
            <thead className="sticky top-0 bg-[#233662] text-white"><tr>
              <th className="p-3">Master</th><th>Details</th><th className="p-3">Tally action</th>
            </tr></thead>
            <tbody>
              {plan.rows.map(r => <tr className="border-t" key={"party:" + r.name}>
                <td className="p-3">{r.name}<br />{r.kind}</td>
                <td>{r.address}, {r.city}, {r.country}<br />{[r.trn, r.email, r.phone].filter(Boolean).join(" · ")}
                  <br />{r.credit_days} days · Bill-wise {r.maintain_billwise ? "on" : "off"}</td>
                <td className="p-3">{plan.existing_parties.includes(r.name) ? "Verify only" : "Create"}</td>
              </tr>)}
              {plan.items.map(r => <tr className="border-t" key={"item:" + r.name}>
                <td className="p-3">{r.name}</td>
                <td>{r.parent_group} · {r.unit} · {r.decimal_places} decimals · Batches {r.batchwise ? "on" : "off"}</td>
                <td className="p-3">{plan.existing_items.includes(r.name) ? "Verify only" : "Create"}</td>
              </tr>)}
            </tbody>
          </table>
        </div>
        <p>Approval saves the parties here and creates missing masters in Tally. Existing masters stay unchanged. A conflict pauses setup for review.</p>
        <Button type="button" disabled={busy} onClick={() => void perform(approve)}>Approve import and verify</Button>
        <Button type="button" variant="outline" disabled={busy} onClick={() => setReview(undefined)}>Cancel</Button>
      </>}
    </div>
  </section>;
}

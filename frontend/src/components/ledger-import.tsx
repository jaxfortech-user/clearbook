"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";

type Row = { name: string; group: string; rate?: string; action: "Conflict" | "Verify" | "Create"; note: string };
type Plan = { company: string; company_guid: string; rows: Row[]; review_key: string };
type Job = { id: string; state: string; updated_at: string; payload: Plan; progress: { count?: number; error?: string } };
type Props = {
  busy: boolean; jobs: Job[];
  request: (path: string, body: unknown) => Promise<unknown>;
  perform: (fn: () => Promise<void>) => Promise<void>;
  load: () => Promise<unknown>;
};

function exportReport(job: Job) {
  const quote = (value: string) => {
    const safe = /^\s*[=+@-]/.test(value) ? "'" + value : value;
    return '"' + safe.replaceAll('"', '""') + '"';
  };
  const lines = [
    ["Company", "Company GUID", "Operation", "Last update", "Ledger", "Group", "VAT rate %",
      "Opening AED", "Bill-wise", "Approved action", "Result"],
    ...job.payload.rows.map((row, index) => [
      job.payload.company, job.payload.company_guid, job.id, job.updated_at, row.name, row.group,
      row.rate || "", "0.00", ["Sundry Debtors", "Sundry Creditors"].includes(row.group) ? "Yes" : "No",
      row.action, job.state === "verified" ? "Verified" : index < (job.progress.count || 0) ?
        "Previously checked - final verification pending" : "Pending",
    ]),
  ];
  const url = URL.createObjectURL(new Blob(["\uFEFF", lines.map(line => line.map(quote).join(",")).join("\r\n")],
    { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "Ledger-setup-" + job.id + ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function LedgerImport({ busy, jobs, request, perform, load }: Props) {
  const [review, setReview] = useState<{ plan: Plan; source: string }>();
  const [status, setStatus] = useState("");
  const [failure, setFailure] = useState("");
  const plan = review?.plan;
  const count = (action: string) => plan?.rows.filter(row => row.action === action).length || 0;

  function run(fn: () => Promise<void>) {
    void perform(async () => {
      setStatus(""); setFailure(""); setReview(undefined);
      try { await fn(); }
      catch (e) {
        setStatus("");
        setFailure(e instanceof Error ? e.message : "Ledger setup paused. Check saved operations.");
      } finally { await load(); }
    });
  }

  async function preview(file: File) {
    if (file.size > 1_000_000) throw new Error("Choose a ledger CSV up to 1 MB.");
    const source = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
    setStatus("Reading the connected company and comparing ledger groups and openings…");
    const result = await request("/ledger-import", { ledger_csv: source }) as Plan;
    setReview({ plan: result, source });
    setStatus("");
  }

  async function finish(job: Job) {
    for (let attempt = 0; attempt <= job.payload.rows.length + 1; attempt++) {
      setStatus("Checking " + job.payload.company + " · " + (job.progress.count || 0) + " of " + job.payload.rows.length + " checked");
      job = await request("/jobs/" + job.id + "/resume", {}) as Job;
      if (job.state === "verified") {
        setStatus("Ready for the reviewed chart · Tally verified all " + job.payload.rows.length + " ledgers in " + job.payload.company + ".");
        return;
      }
      if (job.state !== "pending") throw new Error(job.progress.error || "Setup paused. Review the saved operation.");
    }
    throw new Error("Setup paused. Check progress before resuming.");
  }

  return <section id="accounting-ledgers" className="my-5 overflow-hidden rounded-xl border border-blue-200">
    <div className="bg-[#19274c] px-5 py-4 font-semibold text-white">
      <span className="border-l-4 border-[#efb94e] pl-3">Accounting ledger setup</span>
    </div>
    <div className="space-y-4 bg-blue-50/40 p-5">
      <p>Select Ledger_Masters.csv from Company Setup. Use zero openings. Complete party setup first. Existing Tally ledgers will only be checked.</p>
      <input aria-label="Accounting ledger CSV" type="file" accept=".csv" disabled={busy} onChange={e => {
        const file = e.target.files?.[0];
        e.target.value = "";
        if (file) run(() => preview(file));
      }} />
      {status && <div role="status" className="rounded-lg bg-blue-100 p-3">{status}</div>}
      {failure && <div role="alert" className="rounded-lg bg-red-50 p-3 text-red-800">{failure}</div>}
      {plan && review && <>
        <div><strong>{plan.company}</strong> · {plan.company_guid}</div>
        <div className="font-semibold">{count("Create")} to create · {count("Verify")} to verify · {count("Conflict")} conflicts</div>
        <div className="max-h-96 overflow-auto rounded-lg border bg-white text-sm">
          <table className="w-full text-left">
            <thead className="sticky top-0 bg-[#233662] text-white"><tr>
              {["Ledger", "Group", "Action", "Review"].map(h => <th className="p-3" key={h}>{h}</th>)}
            </tr></thead>
            <tbody>{plan.rows.map(r => <tr key={r.name} className={r.action === "Conflict" ? "bg-amber-50 text-amber-900" : "border-t"}>
              <td className="p-3">{r.name}</td><td className="p-3">{r.group}{r.rate && " · VAT " + r.rate + "%"}</td>
              <td className="p-3 font-semibold">{r.action}</td><td className="p-3">{r.note}</td>
            </tr>)}</tbody>
          </table>
        </div>
        <p>{count("Conflict") ? "Resolve the highlighted conflicts and select the file again." :
          "Confirm the company and all rows. Keep this page open during verification. No vouchers or opening entries will be posted."}</p>
        <div className="flex flex-wrap gap-2">
          <Button type="button" disabled={busy || count("Conflict") > 0} onClick={() => run(async () => {
            setStatus("Rechecking the approved chart…");
            const job = await request("/ledger-import", { ledger_csv: review.source, review_key: plan.review_key }) as Job;
            await finish(job);
          })}>Approve and verify ledgers</Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => setReview(undefined)}>Cancel</Button>
        </div>
      </>}
      {jobs.map(job => <details key={job.id} className="rounded-lg border bg-white p-3">
        <summary className="cursor-pointer font-semibold">{job.payload.company} · {job.state.replaceAll("_", " ")} · {job.progress.count || 0}/{job.payload.rows.length} · {job.updated_at.slice(0, 10)}</summary>
        <p className="my-2 break-all">Tally company ID · {job.payload.company_guid}</p>
        <Button type="button" variant="outline" className="mb-3" onClick={() => exportReport(job)}>Download setup report</Button>
        {job.progress.error && <p className="text-red-800">{job.progress.error}</p>}
        <div className="max-h-56 overflow-auto text-sm">{job.payload.rows.map(row =>
          <div className="border-b py-2" key={row.name}>{row.name} · {row.group} · {row.action}</div>)}</div>
        {job.state !== "verified" && <Button type="button" className="mt-3" disabled={busy} onClick={() => run(() => finish(job))}>Check Tally and resume</Button>}
      </details>)}
    </div>
  </section>;
}

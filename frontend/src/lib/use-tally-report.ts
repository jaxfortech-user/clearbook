import { useEffect, useRef, useState } from "react";
import { api, getClients, type Client } from "@/lib/api";

export interface TallyReportSource {
  client_id: string;
  as_of_date: string;
  source: string;
}

export function useTallyReport<T extends TallyReportSource>(path: "ageing" | "balance-sheet") {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, selectClient] = useState("");
  const [asOfDate, selectDate] = useState("");
  const [report, setReport] = useState<T | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const active = useRef<AbortController | null>(null);

  useEffect(() => {
    let cancelled = false;
    selectDate(new Date().toISOString().slice(0, 10));
    getClients().then(rows => {
      if (cancelled) return;
      setClients(rows);
      selectClient(rows[0]?.id ?? "");
      if (!rows.length) setError("Add a client before reading this report.");
    }).catch(err => {
      if (!cancelled) setError(err instanceof Error ? err.message : "Could not load clients.");
    });
    return () => {
      cancelled = true;
      active.current?.abort();
    };
  }, []);

  function reset() {
    setReport(null);
    setError(null);
  }

  async function load() {
    if (!clientId || !asOfDate || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    reset();
    setLoading(true);
    try {
      const query = new URLSearchParams({ client_id: clientId, as_of_date: asOfDate });
      const data = await api.get<T>(`/api/v1/reports/${path}?${query}`, controller.signal);
      if (controller.signal.aborted) return;
      if (data.source !== "tally_live" || data.client_id !== clientId || data.as_of_date !== asOfDate) {
        throw new Error("Could not verify live Tally data for the selected client and date.");
      }
      setReport(data);
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Could not read Tally.");
    } finally {
      active.current = null;
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  return {
    clients, clientId, asOfDate, report, loading, error, load,
    setClientId(value: string) { reset(); selectClient(value); },
    setAsOfDate(value: string) { reset(); selectDate(value); },
  };
}

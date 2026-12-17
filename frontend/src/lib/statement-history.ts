type StatementPeriod = { period_start: string; period_end: string; bank_account: string };

export function statementHistory<T extends StatementPeriod>(
  rows: T[], ledger: string, period: {from: string; to: string} | null,
): T[] {
  const account = ledger.trim().toLowerCase();
  return rows.filter(row =>
    (!account || row.bank_account.trim().toLowerCase() === account) &&
    (!period || (period.from && period.to && period.from <= period.to &&
      row.period_start <= period.to && row.period_end >= period.from))
  );
}

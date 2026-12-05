/** Parse UTF-8 CSV with quoted fields/newlines, or a JSON array. */
export function parseInventoryImport(text: string): Record<string, any>[] {
  const source = text.replace(/^\uFEFF/, "").trim();
  if (source.startsWith("[")) {
    const rows = JSON.parse(source);
    if (!Array.isArray(rows)) throw new Error("Provide a list of inventory rows.");
    return rows;
  }
  const table: string[][] = [];
  let row: string[] = [], field = "", quoted = false;
  for (let i = 0; i < source.length; i++) {
    const char = source[i];
    if (char === '"') {
      if (quoted && source[i + 1] === '"') { field += '"'; i++; }
      else quoted = !quoted;
    } else if (char === "," && !quoted) { row.push(field.trim()); field = ""; }
    else if ((char === "\n" || char === "\r") && !quoted) {
      if (char === "\r" && source[i + 1] === "\n") i++;
      row.push(field.trim()); table.push(row); row = []; field = "";
    } else field += char;
  }
  if (quoted) throw new Error("An inventory field has an unclosed quote.");
  if (field || row.length) { row.push(field.trim()); table.push(row); }
  const headers = (table.shift() || []).map(value => value.toLowerCase());
  if (new Set(headers).size !== headers.length) throw new Error("Inventory column names must be unique.");
  return table.filter(values => values.some(Boolean)).map((values, index) => {
    if (values.length !== headers.length) throw new Error("Check the columns on inventory row " + (index + 2));
    return Object.fromEntries(headers.map((header, i) => [header, values[i]]));
  });
}

/* MT-808 — pure CSV preview helpers used by ``bulk-invite-sheet.tsx``.
 *
 * Lifted out of the .tsx so the unit-test file (Vitest, node env, no
 * JSX support) can import them without dragging React in. The parser
 * is intentionally minimal: split on newlines, take the first column,
 * filter empties, drop a literal header row. The backend does the
 * proper RFC-4180 parse — this preview only exists so the operator
 * can sanity-check the upload before the multipart POST goes out.
 */

/** Returns up to ``limit`` emails from the first column of ``text``.
 *
 * - Splits on \r?\n so CRLF and LF files both work.
 * - Drops the row if its first cell is literal "email" (header row).
 * - Empty rows are dropped (trailing newlines are common in CSV).
 */
export function parseCsvEmails(text: string, limit = 5): string[] {
  const rows = _firstColumnRows(text);
  return rows.slice(0, limit);
}

/** Counts non-empty data rows (excluding header) for the confirm
 * step. Mirrors ``parseCsvEmails`` but returns the full length so the
 * operator sees the true row count and not just the preview window. */
export function countCsvRows(text: string): number {
  return _firstColumnRows(text).length;
}

function _firstColumnRows(text: string): string[] {
  const rows = text
    .split(/\r?\n/)
    .map((r) => r.split(",")[0]?.trim() ?? "")
    .filter((cell) => cell.length > 0);
  if (rows.length > 0 && rows[0].toLowerCase() === "email") rows.shift();
  return rows;
}

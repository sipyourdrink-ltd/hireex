"use client";

/**
 * Data-table empty-state row (MT-873 MVP).
 *
 * Renders a single full-width row with a centred message. Stays a
 * presentational component so callers can swap copy / illustrations
 * via children without forking the table primitive.
 */

import type * as React from "react";

import { cn } from "@/lib/utils";

interface DataTableEmptyStateProps {
  /** Number of `<th>` cells the placeholder row should span. */
  colSpan: number;
  /** Override message; defaults to "No data". */
  children?: React.ReactNode;
  /** Extra className for the inner <td>. */
  className?: string;
}

/** Render a `<tr><td colSpan…/></tr>` placeholder for an empty table. */
export function DataTableEmptyState({
  colSpan,
  children,
  className,
}: DataTableEmptyStateProps) {
  return (
    <tr>
      <td
        colSpan={colSpan}
        className={cn("h-24 text-center text-sm text-muted-foreground", className)}
      >
        {children ?? "No data"}
      </td>
    </tr>
  );
}

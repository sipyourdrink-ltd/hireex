"use client";

/* Minimal checkbox primitive (T-508).
 *
 * Used by the wizard's preflight step and per-step opt-out rows. We
 * skip Radix here because the only consumer is the wizard — a native
 * <input type="checkbox"> with focus styles keeps the bundle light
 * and avoids a new dependency. The API mirrors Radix's ``onCheckedChange``
 * so call sites read consistently.
 */

import { forwardRef, type ChangeEventHandler } from "react";

import { cn } from "@/lib/utils";

export interface CheckboxProps
  extends Omit<
    React.InputHTMLAttributes<HTMLInputElement>,
    "onChange" | "type"
  > {
  checked?: boolean;
  onCheckedChange?: (checked: boolean) => void;
}

export const Checkbox = forwardRef<HTMLInputElement, CheckboxProps>(
  ({ className, checked, onCheckedChange, disabled, ...props }, ref) => {
    const handleChange: ChangeEventHandler<HTMLInputElement> = (event) => {
      onCheckedChange?.(event.target.checked);
    };

    return (
      <input
        ref={ref}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={handleChange}
        className={cn(
          "size-4 shrink-0 cursor-pointer rounded border border-border",
          "accent-[var(--tier-next)]",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          disabled && "cursor-not-allowed opacity-50",
          className,
        )}
        {...props}
      />
    );
  },
);
Checkbox.displayName = "Checkbox";

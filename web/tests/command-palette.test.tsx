import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { CommandPalette } from "@/components/command-palette";

it("announces the active option while keyboard focus stays on the search field", async () => {
  const run = vi.fn();
  const user = userEvent.setup();
  render(<CommandPalette locale="en" open onOpenChange={vi.fn()} commands={[
    { id: "first", label: "First command", run: vi.fn() },
    { id: "second", label: "Second command", run },
  ]} />);
  const input = screen.getByRole("combobox");
  const list = screen.getByRole("listbox");
  expect(input).toHaveAttribute("aria-controls", list.id);
  expect(input).toHaveFocus();
  await user.keyboard("{ArrowDown}");
  expect(input).toHaveAttribute("aria-activedescendant", screen.getByRole("option", { name: "Second command" }).id);
  expect(screen.getByRole("option", { name: "Second command" })).toHaveAttribute("aria-selected", "true");
  expect(input).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(run).toHaveBeenCalledOnce();
});

it("removes the active descendant when filtering leaves no results", async () => {
  const user = userEvent.setup();
  render(<CommandPalette locale="en" open onOpenChange={vi.fn()} commands={[
    { id: "one", label: "First command", run: vi.fn() },
  ]} />);
  const input = screen.getByRole("combobox");
  await user.type(input, "no such command");
  expect(input).not.toHaveAttribute("aria-activedescendant");
  expect(screen.queryByRole("option")).not.toBeInTheDocument();
});

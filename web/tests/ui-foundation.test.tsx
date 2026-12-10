import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

describe("shared UI foundation", () => {
  it("keeps button and disabled semantics through keyboard and pointer input", async () => {
    const action = vi.fn();
    const disabled = vi.fn();
    const user = userEvent.setup();
    render(<><Button onClick={action}>Save</Button><Button disabled onClick={disabled}>Unavailable</Button></>);
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toHaveAttribute("data-slot", "button");
    await user.tab();
    expect(save).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(action).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Unavailable" }));
    expect(disabled).not.toHaveBeenCalled();
  });

  it("retains Radix mixed state and toggles it once by keyboard", async () => {
    const change = vi.fn();
    function Example() {
      const [checked, setChecked] = useState<boolean | "indeterminate">("indeterminate");
      return <Checkbox aria-label="Select jobs" checked={checked} onCheckedChange={(next) => {
        setChecked(next);
        change(next);
      }} />;
    }
    const user = userEvent.setup();
    render(<Example />);
    const box = screen.getByRole("checkbox", { name: "Select jobs" });
    expect(box).toHaveAttribute("aria-checked", "mixed");
    expect(box).toHaveAttribute("data-state", "indeterminate");
    expect(box.querySelector(".checkbox-minus")).not.toBeNull();
    await user.tab();
    expect(box).toHaveFocus();
    await user.keyboard(" ");
    expect(change).toHaveBeenCalledTimes(1);
    expect(change).toHaveBeenCalledWith(true);
    expect(box).toHaveAttribute("aria-checked", "true");
  });

  it("keeps a labelled input editable and disabled input unavailable", async () => {
    const user = userEvent.setup();
    render(<><label htmlFor="query">Search jobs</label><Input id="query" /><Input aria-label="Disabled" disabled /></>);
    const input = screen.getByRole("textbox", { name: "Search jobs" });
    await user.type(input, "synthetic");
    expect(input).toHaveValue("synthetic");
    expect(input).toHaveAttribute("data-slot", "input");
    expect(screen.getByRole("textbox", { name: "Disabled" })).toBeDisabled();
  });

  it("keeps Radix Select selection and keyboard focus return", async () => {
    const user = userEvent.setup();
    const change = vi.fn();
    render(<Select defaultValue="all" onValueChange={change}>
      <SelectTrigger aria-label="Source"><SelectValue /></SelectTrigger>
      <SelectContent><SelectItem value="all">All sources</SelectItem><SelectItem value="board">Board</SelectItem></SelectContent>
    </Select>);
    const trigger = screen.getByRole("combobox", { name: "Source" });
    await user.tab();
    expect(trigger).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("option", { name: "Board" })).toBeVisible();
    await user.keyboard("{ArrowDown}{Enter}");
    expect(change).toHaveBeenCalledTimes(1);
    expect(change).toHaveBeenCalledWith("board");
    expect(trigger).toHaveTextContent("Board");
  });
});

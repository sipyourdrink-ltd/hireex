"use client";

import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { ArrowUpRight, Search, X, type LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";

import {
  Dialog,
  DialogContent,
  DialogClose,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { t, type Locale } from "@/i18n";

export type PaletteCommand = {
  id: string;
  label: string;
  run: () => void;
  disabled?: boolean;
  shortcut?: string;
  icon?: LucideIcon;
};

export type PaletteContext = {
  route?: string;
  selectedCount?: number;
  matchingCount?: number;
  openItemId?: string | null;
};

export type CommandPaletteProps = {
  locale: Locale;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  commands: readonly PaletteCommand[];
  context?: PaletteContext;
  /** Register the Ctrl/Cmd+K opener. Page-level palettes win over the shell. */
  shortcut?: boolean;
  /** Capture the shortcut before the shell's bubble listener sees it. */
  shortcutCapture?: boolean;
};

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  return (
    target.tagName === "INPUT" ||
    target.tagName === "TEXTAREA" ||
    target.tagName === "SELECT" ||
    target.isContentEditable
  );
}

export function CommandPalette({
  locale,
  open,
  onOpenChange,
  commands,
  context,
  shortcut = true,
  shortcutCapture = false,
}: CommandPaletteProps) {
  const listboxId = useId();
  const previousFocus = useRef<HTMLElement | null>(null);
  const searchField = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (needle === "") {
      return commands;
    }
    return commands.filter((command) => command.label.toLowerCase().includes(needle));
  }, [commands, query]);

  useEffect(() => {
    if (!shortcut) {
      return;
    }
    const handler = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing) {
        return;
      }
      if (!(event.metaKey || event.ctrlKey) || event.altKey) {
        return;
      }
      if (event.key.toLowerCase() !== "k") {
        return;
      }
      if (isEditableTarget(event.target) ||
          (event.target instanceof Element && event.target.closest('[role="dialog"], [role="menu"]'))) {
        return;
      }
      event.preventDefault();
      onOpenChange(true);
    };
    document.addEventListener("keydown", handler, shortcutCapture);
    return () => document.removeEventListener("keydown", handler, shortcutCapture);
  }, [onOpenChange, shortcut, shortcutCapture]);

  const changeOpen = useCallback(
    (next: boolean) => {
      if (!next) {
        setQuery("");
        setActiveIndex(0);
      }
      onOpenChange(next);
    },
    [onOpenChange],
  );

  const run = useCallback(
    (command: PaletteCommand | undefined) => {
      if (!command || command.disabled) {
        return;
      }
      command.run();
      changeOpen(false);
    },
    [changeOpen],
  );

  const activeOption =
    filtered.length === 0 ? 0 : Math.min(activeIndex, filtered.length - 1);

  useEffect(() => {
    if (open && filtered.length > 0) {
      document.getElementById(`${listboxId}-option-${activeOption}`)?.scrollIntoView({ block: "nearest" });
    }
  }, [activeOption, filtered.length, listboxId, open]);

  const onInputKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveIndex((index) => (filtered.length === 0 ? 0 : (index + 1) % filtered.length));
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveIndex((index) =>
        filtered.length === 0 ? 0 : (index - 1 + filtered.length) % filtered.length,
      );
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      run(filtered[activeOption]);
    }
  };

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent className="palette-dialog" showCloseButton={false}
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
          searchField.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          if (previousFocus.current?.isConnected) {
            event.preventDefault();
            previousFocus.current.focus({ preventScroll: true });
          }
        }}
      >
        <div className="palette-title">
          <DialogTitle>{t(locale, "palette.title")}</DialogTitle>
          <DialogClose asChild>
            <Button type="button" variant="ghost" className="shell-icon-button" aria-label={t(locale, "triage.close")}>
              <X className="size-[18px]" aria-hidden />
            </Button>
          </DialogClose>
        </div>
        <DialogDescription className="sr-only">
          {t(locale, "palette.description")}
        </DialogDescription>
        <label className="palette-search">
          <Search className="size-4" aria-hidden />
          <input
            type="text"
            ref={searchField}
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={filtered.length > 0}
            aria-controls={filtered.length > 0 ? listboxId : undefined}
            aria-activedescendant={filtered.length > 0 ? listboxId + "-option-" + activeOption : undefined}
            aria-label={t(locale, "palette.search")}
            placeholder={t(locale, "palette.search")}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setActiveIndex(0);
            }}
            onKeyDown={onInputKeyDown}
          />
        </label>
        <p className="palette-count" data-testid="command-count" aria-live="polite">
          {t(locale, "palette.count", { count: filtered.length })}
        </p>
        {filtered.length > 0 ? (
          <ul
            id={listboxId}
            className="palette-list"
            role="listbox"
            aria-label={t(locale, "palette.list")}
          >
            {filtered.map((command, index) => (
              <li
                key={command.id}
                id={listboxId + "-option-" + index}
                role="option"
                aria-selected={index === activeOption}
                aria-disabled={command.disabled ? "true" : undefined}
                className="palette-option"
                data-disabled={command.disabled ? "true" : undefined}
                onMouseEnter={() => setActiveIndex(index)}
                onClick={() => run(command)}
              >
                {command.icon ? <command.icon className="size-4" aria-hidden /> : <ArrowUpRight className="size-4" aria-hidden />}
                <span>{command.label}</span>
                {command.shortcut ? <kbd dir="ltr" className="shell-shortcut" aria-hidden>{command.shortcut}</kbd> : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="palette-empty">{t(locale, "palette.empty")}</p>
        )}
        <p className="sr-only" aria-live="polite">
          {context?.route ?? ""}
        </p>
      </DialogContent>
    </Dialog>
  );
}

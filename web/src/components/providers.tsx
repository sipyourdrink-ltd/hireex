"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Check, CircleAlert, Info, TriangleAlert, X } from "lucide-react";
import { ThemeProvider } from "next-themes";
import { useState } from "react";
import { Toaster } from "sonner";

import { CommandPalette } from "@/components/command-palette";
import { ShortcutsHelpDialog } from "@/components/shortcuts-help-dialog";
import { useCommandPalette } from "@/hooks/use-command-palette";

function ShortcutsHelpBridge() {
  const open = useCommandPalette((s) => s.shortcutsHelpOpen);
  const setOpen = useCommandPalette((s) => s.setShortcutsHelpOpen);
  return <ShortcutsHelpDialog open={open} onOpenChange={setOpen} />;
}

export function Providers({ children }: { children: React.ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            refetchOnWindowFocus: false,
            staleTime: 30_000,
          },
        },
      }),
  );

  return (
    <ThemeProvider attribute="class" defaultTheme="dark" enableSystem>
      <QueryClientProvider client={queryClient}>
        {children}
        <CommandPalette />
        <ShortcutsHelpBridge />
        <Toaster
          position="top-right"
          richColors
          duration={4000}
          icons={{
            success: <Check className="size-4" />,
            error: <X className="size-4" />,
            warning: <TriangleAlert className="size-4" />,
            info: <Info className="size-4" />,
            loading: <CircleAlert className="size-4" />,
          }}
        />
      </QueryClientProvider>
    </ThemeProvider>
  );
}

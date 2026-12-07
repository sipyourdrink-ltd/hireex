import type { Metadata } from "next";
import type { ReactNode } from "react";

import { SHELL_STORAGE_KEYS } from "@/components/navigation";

import "./globals.css";

export const metadata: Metadata = {
  title: "Hireex",
  description: "Hireex job-search workspace.",
};

const bootstrap = `(function(){try{
var root=document.documentElement;
var theme=localStorage.getItem("${SHELL_STORAGE_KEYS.theme}")||"system";
var dark=theme==="dark"||(theme==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches);
root.classList.toggle("dark",dark);
root.setAttribute("data-theme",theme);
var locale=localStorage.getItem("${SHELL_STORAGE_KEYS.locale}");
if(locale!=="en"&&locale!=="ru"&&locale!=="he"){locale="en";}
root.setAttribute("lang",locale);
root.setAttribute("dir",locale==="he"?"rtl":"ltr");
}catch(e){}})();`;

export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: bootstrap }} />
      </head>
      <body>{children}</body>
    </html>
  );
}

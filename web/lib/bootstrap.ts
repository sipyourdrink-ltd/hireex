import { SHELL_STORAGE_KEYS } from "@/lib/shell-storage";

/**
 * Applies stored appearance and edition preferences before the first paint.
 * A direct `/ru` or `/he` path always wins over the stored locale; the
 * prefix-free English path may still honour a stored preference.
 */
export function bootstrapScript(): string {
  return `(function(){try{
var root=document.documentElement;
var theme=localStorage.getItem("${SHELL_STORAGE_KEYS.theme}")||"system";
if(theme!=="light"&&theme!=="dark"&&theme!=="system"){theme="system";}
var dark=theme==="dark"||(theme==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches);
root.classList.toggle("dark",dark);
root.setAttribute("data-theme",theme);
var path=window.location.pathname;
var locale=path==="/ru"||path.indexOf("/ru/")===0?"ru":path==="/he"||path.indexOf("/he/")===0?"he":"";
if(locale===""){locale=localStorage.getItem("${SHELL_STORAGE_KEYS.locale}");}
if(locale!=="en"&&locale!=="ru"&&locale!=="he"){locale="en";}
root.setAttribute("lang",locale);
root.setAttribute("dir",locale==="he"?"rtl":"ltr");
}catch(e){}})();`;
}

export const BOOTSTRAP_SCRIPT = bootstrapScript();

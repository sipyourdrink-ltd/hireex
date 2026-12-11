import { LOCALE_RUNTIME_SOURCE } from "@/lib/locale-core";
import { SHELL_STORAGE_KEYS } from "@/lib/shell-storage";

const THEME_SOURCE = `var root=document.documentElement;
var theme=localStorage.getItem("${SHELL_STORAGE_KEYS.theme}")||"system";
if(theme!=="light"&&theme!=="dark"&&theme!=="system"){theme="system";}
var palette=localStorage.getItem("${SHELL_STORAGE_KEYS.palette}")||"oat";
if(palette!=="oat"&&palette!=="espresso"){palette="oat";}
var dark=theme==="dark"||(theme==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches);
root.classList.toggle("dark",dark);
root.setAttribute("data-theme",theme);
root.setAttribute("data-palette",palette);`;

/** Appearance only; safe on pages that must keep an English first byte. */
export const THEME_BOOTSTRAP_SCRIPT = `(function(){try{${THEME_SOURCE}}catch(e){}})();`;

/**
 * Applies stored appearance preferences before the first paint and resolves the
 * edition with the same runtime helpers the app uses. Only an explicitly
 * registered edition-ready path may redirect, so a stored preference cannot
 * send an unimplemented `/jobs` to `/he/jobs`.
 */
export function bootstrapScript(): string {
  return `(function(){try{var localeRuntime=${LOCALE_RUNTIME_SOURCE};
${THEME_SOURCE}
var path=window.location.pathname;
var stored=null;
try{stored=localStorage.getItem("${SHELL_STORAGE_KEYS.locale}");}catch(e){stored=null;}
var acceptLanguage=(navigator.languages&&navigator.languages.length?navigator.languages.join(","):(navigator.language||""));
var locale=localeRuntime.resolveLocale({pathname:path,stored:stored,cookie:localeRuntime.readLocaleCookie(document.cookie),acceptLanguage:acceptLanguage});
if(localeRuntime.localeFromPath(path)==="en"&&locale!=="en"&&localeRuntime.isEditionReadyPath(path)){
var current=path+window.location.search+window.location.hash;
var target=localeRuntime.localePath(locale,current);
if(target!==current){window.location.replace(target);return;}
}
root.setAttribute("lang",locale);
root.setAttribute("dir",locale==="he"?"rtl":"ltr");
}catch(e){}})();`;
}

export const BOOTSTRAP_SCRIPT = bootstrapScript();

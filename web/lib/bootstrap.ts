import { LOCALE_RUNTIME_SOURCE } from "@/lib/locale-core";
import { SHELL_STORAGE_KEYS } from "@/lib/shell-storage";

/**
 * Applies stored appearance preferences before the first paint and resolves the
 * edition with the same runtime helpers the app uses. A prefix-free path that
 * resolves to Russian or Hebrew is redirected before the body paints, so an
 * English body can never appear under Hebrew chrome.
 */
export function bootstrapScript(): string {
  return `(function(){try{${LOCALE_RUNTIME_SOURCE}
var root=document.documentElement;
var theme=localStorage.getItem("${SHELL_STORAGE_KEYS.theme}")||"system";
if(theme!=="light"&&theme!=="dark"&&theme!=="system"){theme="system";}
var dark=theme==="dark"||(theme==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches);
root.classList.toggle("dark",dark);
root.setAttribute("data-theme",theme);
var path=window.location.pathname;
var stored=null;
try{stored=localStorage.getItem("${SHELL_STORAGE_KEYS.locale}");}catch(e){stored=null;}
var acceptLanguage=(navigator.languages&&navigator.languages.length?navigator.languages.join(","):(navigator.language||""));
var locale=resolveLocale({pathname:path,stored:stored,cookie:readLocaleCookie(document.cookie),acceptLanguage:acceptLanguage});
if(localeFromPath(path)==="en"&&locale!=="en"){
var current=path+window.location.search+window.location.hash;
var target=localePath(locale,current);
if(target!==current){window.location.replace(target);return;}
}
root.setAttribute("lang",locale);
root.setAttribute("dir",locale==="he"?"rtl":"ltr");
}catch(e){}})();`;
}

export const BOOTSTRAP_SCRIPT = bootstrapScript();

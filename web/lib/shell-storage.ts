import { LOCALE_COOKIE } from "./locale-core";

export const SHELL_STORAGE_KEYS = {
  theme: "hireex.theme",
  palette: "hireex.palette",
  rail: "hireex.rail",
  locale: LOCALE_COOKIE,
} as const;

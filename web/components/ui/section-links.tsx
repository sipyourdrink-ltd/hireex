"use client"

import { useEffect, useRef } from "react"
import type { LucideIcon } from "lucide-react"

type Destination = { id: string; label: string; icon: LucideIcon }

/** Stable in-page destinations. Links still work before hydration and on reload. */
export function SectionLinks({ label, links }: { label: string; links: Destination[] }) {
  const nav = useRef<HTMLElement>(null)
  useEffect(() => {
    // The browser may have attempted fragment navigation before the profile loaded.
    const hash = window.location.hash
    if (!hash || !Array.from(nav.current?.querySelectorAll("a") ?? []).some((link) => link.hash === hash)) return
    const frame = requestAnimationFrame(() => {
      if (document.activeElement !== document.body || window.scrollY || window.location.hash !== hash) return
      const target = document.getElementById(hash.slice(1))
      target?.focus({ preventScroll: true })
      target?.scrollIntoView?.({ block: "start" })
    })
    return () => cancelAnimationFrame(frame)
  }, [])

  return (
    <nav ref={nav} className="section-links" aria-label={label}>
      {links.map(({ id, label, icon: Icon }) => (
        <a href={`#${id}`} key={id}>
          <Icon className="size-4 shrink-0" aria-hidden />
          {label}
        </a>
      ))}
    </nav>
  )
}

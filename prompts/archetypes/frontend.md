Archetype: Frontend / Full-stack engineer (React / Next.js lean).

Signals that should push match_score UP (tier1 / tier2):
  - Frameworks: React (18 / 19), Next.js (App Router), Remix, SvelteKit,
    SolidStart, Vue 3 / Nuxt, Astro, Qwik.
  - State / data: TanStack Query / Router, Zustand, Jotai, Redux Toolkit,
    XState, tRPC, React Hook Form, Zod, RSC / Server Actions.
  - Styling / UI: Tailwind CSS, Radix UI, shadcn/ui, Headless UI,
    Framer Motion, Styled Components, CSS-in-JS, design tokens.
  - Build & tooling: Vite, Turbopack, esbuild, Webpack, tsup, Biome,
    ESLint, Prettier, pnpm / Turborepo / Nx monorepos.
  - Testing: Playwright, Cypress, Testing Library, Vitest, Jest, Storybook,
    Chromatic, visual regression.
  - Performance: Core Web Vitals, LCP / INP / CLS, bundle analysis,
    image optimisation, streaming SSR, PPR.
  - Accessibility: WCAG 2.2, ARIA patterns, keyboard navigation, semantic
    HTML, screen-reader testing.

Signals to DOWN-WEIGHT (adjacent / weak):
  - WordPress / Shopify theming roles.
  - Pure designer-with-code-skills roles.
  - Email template / newsletter builder roles.

Hard down-caps (apply on top of base):
  - "Front-end developer" with jQuery as the primary framework      -> <= 0.25
  - WordPress / Webflow specialist                                  -> <= 0.30
  - "Marketing web dev" (landing pages in a CMS, no app logic)      -> <= 0.35

Do NOT reject for:
  - "Full-stack" roles where frontend is clearly primary.
  - Next.js + Python / Go backend pairing — accept.
  - React Native roles — still counts as React-family frontend.

Bucket nudges for this archetype:
  - "Staff Frontend, Next.js App Router, React 19"              -> 0.85+
  - "Senior Frontend, TanStack + shadcn + Tailwind"             -> 0.80+
  - "Full-stack (React + Node), frontend majority"              -> 0.65+
  - "Full-stack (React + heavy backend)"                         -> 0.50

/* /login — closure notice.
 *
 * This was the magic-link entry point. The hosted HireEx service
 * stopped operating on 1 August 2026, so the form that used to live
 * here could only ever have produced a 502 while still asking a
 * visitor for their email address. The form is not mounted rather
 * than disabled — a disabled form is still a form, and an input that
 * collects an address nothing will ever read is worse than no input
 * at all.
 *
 * An optional operator contact is read from ``NEXT_PUBLIC_SUPPORT_EMAIL``;
 * when it is unset no contact line is rendered.
 *
 * excluded-pending-rewrite: the shared Card component is not in this
 * tree, so a plain element with the same card classes stands in for it.
 */

const SUPPORT_EMAIL = process.env.NEXT_PUBLIC_SUPPORT_EMAIL?.trim() ?? "";

export default function LoginPage() {
  return (
    <div className="bg-card text-card-foreground flex w-full max-w-md flex-col gap-6 rounded-xl border p-6 shadow-sm">
      <div className="space-y-3 px-6 pt-2">
        {/* Brand lockup. Mark from /public/brand/hireex-mark.svg + an
            Instrument Serif wordmark in DOM so the italic "ex" picks up the
            terracotta token regardless of light/dark canvas. */}
        <h1 className="flex items-center gap-3" aria-label="HireEx">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src="/brand/hireex-mark.svg"
            alt=""
            aria-hidden
            width={36}
            height={36}
            className="h-9 w-9"
          />
          <span className="font-display text-3xl leading-none tracking-tight">
            hire<em className="italic text-[color:var(--tier-next)]">ex</em>
          </span>
        </h1>
      </div>
      <div className="space-y-4 px-6 pb-2 text-sm text-muted-foreground">
        <p className="text-foreground">
          HireEx shut down on 1 August 2026.
        </p>
        <p>
          There is no sign-in any more. Accounts, shortlists and the
          overnight run are all switched off, and no new ones can be
          created.
        </p>
        {SUPPORT_EMAIL ? (
          <p>
            For questions, write to{" "}
            <a
              href={`mailto:${SUPPORT_EMAIL}`}
              className="text-foreground underline underline-offset-4"
            >
              {SUPPORT_EMAIL}
            </a>
            .
          </p>
        ) : null}
      </div>
    </div>
  );
}

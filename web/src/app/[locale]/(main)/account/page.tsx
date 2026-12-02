/* /account — read-only profile card. v0 surface: email, plan badge
 * (always "free" until MT-08), sign-out button, support footer. The
 * coding rules forbid server components calling the API directly, so
 * the body is a client component that reads the cached
 * \`useCurrentUser\` query. */
import { AccountCard } from "@/app/[locale]/(main)/account/_components/account-card";

export default function AccountPage() {
  return (
    <div className="mx-auto w-full max-w-xl py-6">
      <AccountCard />
    </div>
  );
}

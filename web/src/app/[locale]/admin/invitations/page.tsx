/* /admin/invitations — pending list + bulk approve (MT-19).
 * MT-808: ultra-admin invite tools (single + CSV bulk) live above
 * the table so the operator can fire invites without leaving the
 * surface that shows the resulting rows. */
import { BulkInviteSheet } from "./_components/bulk-invite-sheet";
import { InviteForm } from "./_components/invite-form";
import { InvitationsTable } from "./_components/invitations-table";

export default function AdminInvitationsPage() {
  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <div className="flex justify-end">
          <BulkInviteSheet />
        </div>
        <InviteForm />
      </div>
      <InvitationsTable />
    </div>
  );
}

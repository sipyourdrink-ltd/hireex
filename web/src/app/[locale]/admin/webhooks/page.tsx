/* /admin/webhooks — last 100 inbox rows + drift queue (MT-19). */
import { WebhooksTable } from "./_components/webhooks-table";

export default function AdminWebhooksPage() {
  return <WebhooksTable />;
}

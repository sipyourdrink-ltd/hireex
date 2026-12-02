/* MT-806 — admin Jobs Browser route.
 *
 * Mounted at ``/admin/jobs-browser``. The admin shell layout already
 * 404s for non-admins via ``useEntitlement("admin")`` + the middleware
 * redirect, so this page assumes the user passed both gates by the
 * time it renders.
 */
import { JobsBrowserTable } from "./_components/jobs-browser-table";

export default function AdminJobsBrowserPage() {
  return <JobsBrowserTable />;
}

/* `/agent` lands directly on the Overview tab — keeps the URL canonical
 *  while the sub-nav highlights "Overview". */
import { redirect } from "next/navigation";

export default function AgentRootPage() {
  redirect("/agent/overview");
}

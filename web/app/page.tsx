import { API_BASE } from "@/lib/api-base";

export default function Home() {
  return (
    <main>
      <h1>Hireex web toolchain</h1>
      <p>
        This page verifies the static export pipeline and the pinned frontend toolchain.
        It is not a product screen.
      </p>
      <dl>
        <div>
          <dt>Output</dt>
          <dd>static export</dd>
        </div>
        <div>
          <dt>API base</dt>
          <dd>
            <code>{API_BASE}</code>
          </dd>
        </div>
      </dl>
    </main>
  );
}

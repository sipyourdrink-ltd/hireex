# Personal Hireex on a computer, VPS or NAS

[Download Hireex-Start.html](./Hireex-Start.html) and open it locally in your browser.
The offline wizard is in Russian. It generates a Compose file and commands for your
chosen host, port and storage layout. It never connects to Docker, handles a key
or asks for a password. The equivalent steps in English follow below.

Use a **trusted, single-owner machine**. Lite has no login. Other users or
untrusted processes that can reach the app on that host may act as the owner.
Keep the app on loopback. Use Docker Engine 28 or later, a recent Docker Compose
with `--wait`, Git, curl and a POSIX shell. Check the active Docker context,
available storage, network capacity and CPU architecture on the chosen host.
Some NAS products ship older container runtimes. This guide assumes local Docker
on each host running the commands.

## New installation

Run in the root of a trusted checkout on the selected machine. Repository
access is required. Review the selected commit first. The build reads the
committed tree and excludes local changes. Verify that the project name
`hireex-personal` and its workspace volume are unused before a fresh install.
A new workspace will not import your existing Lite data.

```sh
rev=$(git rev-parse --verify HEAD) &&
export HIREEX_IMAGE="hireex-personal:$rev" &&
git archive --format=tar "$rev" | docker build -t "$HIREEX_IMAGE" - &&
docker compose -p hireex-personal -f deploy/personal/compose.personal.yaml up -d --no-build --pull never --wait &&
curl -fsS http://127.0.0.1:51075/api/healthz
```

The source build needs internet access. You can also supply an already loaded,
reviewed Hireex image for the host architecture as `HIREEX_IMAGE` and skip the
build. Keep its exact reference, project name, volume name, port and Compose
file for the next start. If Docker cannot allocate a network, stop and ask the
host administrator for capacity. Never remove other projects' networks.

Wait for `ready: true`. The in-container port is always 8080. Only the host
port changes. Use the wizard if 51075 is in use. It generates the corresponding
browser, SSH and HTTP-backed MCP addresses. Use the path to the downloaded
Compose file in subsequent commands.

To stop without removing data, set the same `HIREEX_IMAGE` in your shell and run

```sh
docker compose -p hireex-personal -f deploy/personal/compose.personal.yaml stop
```

## Existing Lite installation

Do not run the new-install recipe. Back up the workspace and verify your restore
procedure first. The wizard's existing-install path only supports the original
`compose.lite.yml` project, container, `hireex-lite-data` volume and unchanged
`hireex:candidate` image. Keep the same working directory, environment and
project. It checks the image and volume before recreating the service.
This causes downtime. The override file replaces the full ports list and needs
Compose with [!override support](https://docs.docker.com/reference/compose-file/merge/).
Review the effective port mapping before continuing. Never attach the same
workspace to a second instance. For an install made with `install.sh`, use its
own upgrade procedure.

To return to the previous port with that same verified image and project,
run `docker compose -f compose.lite.yml up -d --no-build --pull never --wait`
and restore your previous browser and MCP addresses.

## Connect from your computer

For a remote host use an existing trusted SSH alias with forwarding enabled.
Replace `hireex-vps` with that alias. Run this on your own computer and leave
the terminal open while using the application.

```sh
ssh -N -T -o ExitOnForwardFailure=yes -L 127.0.0.1:51075:127.0.0.1:51075 hireex-vps
```

Open [Hireex](http://localhost:51075/) or [the Russian interface](http://localhost:51075/ru).
Ctrl+C closes the SSH connection. It leaves the remote instance running.
For the [HTTP-backed local MCP client](../../docs/agent-setup.md) set
`HIREEX_MCP_API_URL=http://127.0.0.1:51075/api` in the client environment.
The model running on your laptop is not automatically available on the server.

## Other devices

Do not point a public tunnel at passwordless Lite. A separate authenticated
deployment needs verified sign-in, host validation, session handling and an
owner-only access policy. Cloudflare Access, Tailscale Serve, ngrok, mobile and
TV access are outside this personal Compose profile. The wizard creates no
external routes. See the [release plan](../../docs/release-plan.md) before
considering an authenticated deployment.

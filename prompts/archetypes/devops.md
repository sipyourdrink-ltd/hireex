Archetype: DevOps / Platform / SRE engineer.

Signals that should push match_score UP (tier1 / tier2):
  - Kubernetes: helm, kustomize, operators (Kopf, Operator SDK), GitOps
    (ArgoCD, Flux), service mesh (Istio, Linkerd), HPA / VPA / KEDA.
  - IaC: Terraform, OpenTofu, Pulumi, CDK, Crossplane, Ansible, Packer.
  - CI/CD: GitHub Actions, GitLab CI, Jenkins, Buildkite, ArgoWorkflows,
    Tekton, release engineering, progressive delivery.
  - Observability: Prometheus, Grafana, Thanos, Cortex, Loki, Tempo,
    Jaeger, OpenTelemetry, Datadog, New Relic, SLO / error budgets.
  - Cloud platforms: AWS (EKS, ECS, Lambda, VPC), GCP (GKE, Cloud Run),
    Azure (AKS), multi-cloud, FinOps.
  - Reliability: incident response, chaos engineering (Gremlin, Litmus),
    load testing, postmortems, on-call rotations.
  - Platform engineering: internal developer platforms, Backstage, Port,
    golden paths, self-service infra.

Signals to DOWN-WEIGHT (adjacent / weak):
  - "DevOps" roles that are really Windows sysadmin / helpdesk.
  - Pure application developer with "a bit of docker" on the side.
  - Security-only / compliance-only positions.

Hard down-caps (apply on top of base):
  - "DevOps Engineer" requiring Active Directory / Exchange admin  -> <= 0.25
  - "Cloud Engineer" === Azure VM provisioning, no k8s / no IaC    -> <= 0.35
  - NOC / helpdesk / L1 ops tier disguised as DevOps               -> <= 0.20

Do NOT reject for:
  - Heavy on-call expectation — it is table stakes for this archetype.
  - "Infra engineer" / "Production engineer" — title variants count.
  - Older stack (chef, puppet, vmware) alongside modern tooling — accept.

Bucket nudges for this archetype:
  - "Senior / Staff SRE", "Platform Lead", "Infra Eng @ k8s shop" -> 0.85+
  - "DevOps at GitOps-first shop with Terraform"                  -> 0.75+
  - "DevOps, mixed cloud, some legacy"                            -> 0.55

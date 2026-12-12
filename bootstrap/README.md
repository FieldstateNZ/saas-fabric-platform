# Bootstrap

The smallest set of resources that turns a Kubernetes cluster into a SaaS Fabric
platform. Three files, one command.

| File | What it is |
|---|---|
| [`../argocd/projects`](../argocd/projects/) | the `AppProject`s that bound what each layer may read and write. Created here because the root Application cannot start without one, then reconciled from Git |
| [`root-application.yaml`](root-application.yaml) | the root Application — the single resource that hands the cluster to Argo CD |
| [`components/environment-config`](components/environment-config/kustomization.yaml) | points the root Application at one environment |

Its repository and ref are placeholders too, filled from the environment's
source binding by
[`environments/components/source`](../environments/components/source/kustomization.yaml).

The environment's bootstrap kustomization adds two more: that environment's
ConfigMap, and [`argocd/runtime`](../argocd/runtime/) — the Argo CD behaviour
the platform depends on, which must be active before the first wave-ordered
sync.

## Applying it

```bash
kubectl apply --server-side --field-manager=saas-fabric-platform \
  -k environments/lucentroot/bootstrap
```

or, for production:

```bash
kubectl apply --server-side --field-manager=saas-fabric-platform \
  -k environments/production/bootstrap
```

`--server-side` is required. The bootstrap set includes a partial `argocd-cm`
that adds one key to a ConfigMap Argo CD's installer owns; server-side apply
co-owns that key and leaves the rest alone.

The full prerequisites — Argo CD, repository access, and the external secrets
that cannot originate from OpenBao yet — are in
[docs/bootstrap.md](../docs/bootstrap.md).

## Why the command lives under `environments/`

The root Application differs between environments in three fields: the path it
watches, and the repository and ref it follows. The path comes from
`environments/<environment>/config/platform.yaml`, the one place an environment
describes itself. The repository and ref come from that environment's
`source/source.yaml`, the same binding its child Applications use — Argo
binding rather than an environmental fact, so deliberately not in the
ConfigMap, and a build input that never reaches the cluster.

Each environment therefore has a small `bootstrap/` kustomization that combines
this directory, `argocd/runtime` and its own configuration.
`kubectl apply -k environments/production/bootstrap` reads as what it does:
bootstrap this cluster as production.

Building this directory on its own is valid Kustomize but yields placeholders;
apply it only through an environment. Another organisation's instance does the
same from its own repository, naming this directory by URL at a release tag —
see [docs/instances.md](../docs/instances.md).

## After this

Nothing else is applied by hand — including releases. Production follows
`refs/heads/production`, and promotion advances that branch rather than
re-applying anything. `selfHeal: true` means an imperative change to a platform
resource is reverted, which is the system working. See
[docs/releases.md](../docs/releases.md).

## What is deliberately not here

- **Argo CD itself.** Installed before this runs, by `saas-fabric-hosting` or by
  an operator. A platform cannot install the thing that installs it. The Argo CD
  *behaviour* the platform depends on is owned here — see
  [`argocd/runtime/README.md`](../argocd/runtime/README.md).
- **Secrets.** `keycloak-admin` and the `platform-tls` certificate are created
  out of band and referenced by name.
- **Ongoing ownership of the projects.** The bootstrap set creates them; Argo CD
  reconciles them thereafter, so changing a project is a merge rather than a
  re-apply. See [`argocd/projects/README.md`](../argocd/projects/README.md).

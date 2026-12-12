# Instances

An **instance** is one organisation's running SaaS Fabric platform: its
environments, their configuration, and the Git binding that puts this
repository's definitions on its clusters. Fieldstate's own instance —
LucentRoot and production — lives in this repository. Another organisation's
lives in a repository of its own and consumes these definitions **pinned to a
release tag**, never copied.

```text
definitions   FieldstateNZ/saas-fabric-platform @ vX.Y.Z
              application definitions, shared values.yaml, Argo CD projects
              and runtime, bootstrap, the components below
                  ↑ named by URL at a tag
instance      <organisation>/<platform repository> @ main
              environments/<environment>/  overlays/<environment>  for each
              Kustomize-sourced application it runs
```

Nothing in the definitions names an instance, and nothing in an instance edits
the definitions. The rest of this document is the contract between them.

## The source binding

Every `repoURL` and `targetRevision` in the definitions that points at Git is a
`PLACEHOLDER`. Each environment fills them from one input,
`environments/<environment>/source/source.yaml`:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: platform-source
  annotations:
    config.kubernetes.io/local-config: "true"
data:
  definitionsRepoURL: https://github.com/FieldstateNZ/saas-fabric-platform.git
  definitionsRevision: v0.1.0
  instanceRepoURL: https://github.com/<organisation>/<repository>.git
  instanceRevision: main
```

`config.kubernetes.io/local-config` makes it a build input: Kustomize reads it
and drops it, so it never reaches a cluster. That keeps the Git ref out of the
environment's runtime configuration, as [environments/README.md](../environments/README.md#the-git-ref-is-not-environment-configuration)
requires.

[`environments/components/source`](../environments/components/source/kustomization.yaml)
applies it:

| What | Repository | Ref |
|---|---|---|
| the root Application (`environments/<environment>`) | instance | `instanceRevision` |
| a Kustomize-sourced Application (`applications/<class>/<name>/overlays/<environment>`) | instance | `instanceRevision` |
| a Helm-sourced Application's `$platform` — its shared `values.yaml` | definitions | `definitionsRevision` |
| a Helm-sourced Application's `$instance` — `environments/<environment>/config/<name>.yaml` | instance | `instanceRevision` |
| every AppProject's first `sourceRepos` entry | instance | — |

For Fieldstate's own environments the two repositories are the same one and the
two refs are the same ref (`main` for LucentRoot, `production` for production).
An instance elsewhere also includes
[`environments/components/instance-repository`](../environments/components/instance-repository/kustomization.yaml),
which adds the definitions repository to each AppProject's `sourceRepos` — kept
separate because Argo CD refuses a project that lists one repository twice.

## An instance repository's layout

```text
environments/<environment>/
├── kustomization.yaml          what the environment runs; names the definitions by URL at the tag
├── bootstrap/kustomization.yaml
├── source/
│   ├── kustomization.yaml      resources: [source.yaml]
│   └── source.yaml             the source binding, above
├── config/
│   ├── kustomization.yaml      resources: [platform.yaml]
│   ├── platform.yaml           the environment contract, below
│   └── <application>.yaml      Helm values, only where they differ
├── components.yaml             machine-managed by SaaS Fabric Platform Management
├── data-sources.yaml           machine-managed, when there are any
└── placements.yaml             machine-managed, when there are any
applications/<class>/<name>/overlays/<environment>/
                                one per Kustomize-sourced application it runs
```

`environments/<environment>/{components,data-sources,placements}.yaml` keep
exactly the paths and formats [environments/README.md](../environments/README.md)
describes: SaaS Fabric's Platform Management reads and writes them in whichever
repository it is bound to, and every `pinnedIn` path stays under a
`managedRoot` — `applications/` — in that same repository.

### The environment's kustomization

The same shape as [`environments/lucentroot/kustomization.yaml`](../environments/lucentroot/kustomization.yaml),
with each definitions path named by URL at the tag:

```yaml
resources:
  - config
  - source
  - https://github.com/FieldstateNZ/saas-fabric-platform//argocd/projects?ref=v0.1.0
  - https://github.com/FieldstateNZ/saas-fabric-platform//argocd/runtime?ref=v0.1.0
  - https://github.com/FieldstateNZ/saas-fabric-platform//applications/core?ref=v0.1.0
  # and any of: applications/core/tailscale, operator-access,
  # master-instance-credential, master-instance, openbao-seal,
  # applications/catalogue -- each a decision, as for LucentRoot
components:
  - https://github.com/FieldstateNZ/saas-fabric-platform//environments/components/environment-config?ref=v0.1.0
  - https://github.com/FieldstateNZ/saas-fabric-platform//environments/components/source?ref=v0.1.0
  - https://github.com/FieldstateNZ/saas-fabric-platform//environments/components/instance-repository?ref=v0.1.0
```

Its `bootstrap/` names `//bootstrap`, `//argocd/runtime`,
`//bootstrap/components/environment-config`, the two source components, and
`../config` and `../source`.

### Kustomize-sourced applications need the instance's own overlay

A Kustomize-sourced Application syncs `applications/<class>/<name>/overlays/<environment>`
**from the instance repository**. So for each one an environment runs, the
instance carries an overlay at that path that builds on the definitions' base
at the tag and adds what is genuinely its own — hostnames, the image pin
Fabric writes, an environment's RBAC:

```yaml
resources:
  - https://github.com/FieldstateNZ/saas-fabric-platform//applications/core/saas-fabric/base?ref=v0.1.0
images:
  - name: ghcr.io/fieldstatenz/saas-fabric
    newTag: 0.3.0-preview.15
    digest: sha256:...
```

Today that is `keycloak-credentials`, `keycloak-database`, `platform-gateway`,
`secret-store`, `saas-fabric` and `saas-fabric-control-plane` in core, plus
`operator-access`, `master-instance-credential`, `master-instance` and
`openbao-seal` where they are enabled. Some of LucentRoot's overlays carry
resources that are not LucentRoot-specific at all (observation and publication
RBAC, the operator scheme, the Keycloak admin mirror); until they are lifted
into components an overlay can name at a tag, an instance repeats them. That is
the known seam in this contract, and lifting them is a minor release.

### The environment contract

`config/platform.yaml` is the `platform-environment` ConfigMap described in
[environments/README.md](../environments/README.md#the-environment-contract):
`environment`, `domain`, `replicaProfile`, `storageClass` and `previewImages`.
`environment` must equal the directory name: it is what points every
Application at `config/<application>.yaml` and `overlays/<environment>`.

## Pinning, and moving the pin

An instance names the definitions' version in its source binding
(`definitionsRevision`) and in each URL's `?ref=`. They must agree: the first is
what Argo CD reads values from, the second what Kustomize builds. A tag is
immutable (see [releases.md](releases.md#releases-other-instances-consume)), so
a pinned instance changes only when its own repository does. Moving to a new
release is one replacement across the instance repository, in one commit:

```bash
git grep -lz 'v0.1.0' -- environments applications | xargs -0 sed -i 's/v0\.1\.0/v0.2.0/g'
```

followed by whatever that release's notes say an instance must change.

## What an instance gets checked

This repository's CI renders and checks Fieldstate's environments, and
`scripts/test_instances.py` builds a synthetic instance from a checkout to prove
the binding works for a repository that is not this one. It does not check any
real instance's environments: `scripts/render.py` and `scripts/check.py` read
`environments/` in the repository they run from. Until they can be pointed at an
instance repository, an instance validates with `kustomize build` and `yamllint`
of its own, and the guarantees `check.py` gives Fieldstate's environments —
including [preview images](releases.md#preview-images) — are not enforced
there.

## Access

The definitions repository is public; Argo CD and `kubectl apply -k` fetch it
anonymously. A private instance repository needs read credentials for Argo CD
— an Argo CD repository secret — and for whatever runs the bootstrap, before
the first apply. Both are the instance's to create; nothing here supplies them.

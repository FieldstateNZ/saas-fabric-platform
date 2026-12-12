# Environments

Environment configuration is deliberately thin. Application definitions are
shared; an environment describes only what is genuinely different about it.

```text
environments/
├── components/
│   ├── environment-config/          binds shared Applications to one environment
│   ├── source/                      binds them to the repositories and refs it follows
│   └── instance-repository/         for an instance outside this repository
├── lucentroot/
│   ├── kustomization.yaml           which applications this environment runs
│   ├── bootstrap/                   kubectl apply -k environments/lucentroot/bootstrap
│   ├── source/source.yaml           which repositories and refs it follows (build input)
│   ├── components.yaml              what it is asked to run, and the policy that moves it
│   └── config/
│       ├── platform.yaml            the environment contract
│       └── <application>.yaml       Helm values overrides, only where they differ
└── production/
    └── ... the same shape
```

## The environment contract

`config/platform.yaml` is the one place an environment describes itself:

```yaml
environment: lucentroot          production
domain: lucentroot.internal      platform.fieldstate.nz
replicaProfile: development      production
storageClass: local-path         managed-csi
previewImages: allowed           refused
```

Environmental facts only. It is a real ConfigMap, applied to the cluster, so a
cluster can always be asked what it is. It is also the source for the Kustomize
replacement that points every Application at this environment's configuration —
see [`components/environment-config`](components/environment-config/kustomization.yaml).

`environment` is consumed mechanically. `domain`, `replicaProfile` and
`storageClass` are the declared contract that the per-application files below
must agree with. `previewImages` — `allowed` or `refused`, never absent — says
whether a SemVer prerelease image may run here; `scripts/check.py` enforces it
against both `components.yaml` and what renders. See
[docs/releases.md](../docs/releases.md#preview-images).

The same contract is what another organisation's instance repository follows
for its own environments — see [docs/instances.md](../docs/instances.md).

## The Git ref is not environment configuration

Which ref Argo CD follows is deliberately **not** here. It is Argo binding —
promotion state, not a fact about the environment — and putting it in a runtime
ConfigMap would conflate "what this environment is" with "what it is currently
running".

It appears in exactly one file per environment, read by both its
kustomization and its bootstrap, so the root Application and its children
cannot drift apart:

```text
<environment>/source/source.yaml   definitions and instance: repository and ref
```

It is a `ConfigMap` only in shape: `config.kubernetes.io/local-config` keeps it
out of the rendered output, so it is a build input and never a resource on the
cluster. [`components/source`](components/source/kustomization.yaml) reads it.
See [docs/instances.md](../docs/instances.md#the-source-binding) for why there
are two repositories, and why for Fieldstate's environments they are the same.

| Environment | Follows |
|---|---|
| LucentRoot | `main` |
| Production | `production`, a branch only ever fast-forwarded to a release tag |

See [docs/releases.md](../docs/releases.md).

## What an environment currently runs

`components.yaml` is what an environment is **asked** to run: the version of
each component, the commit its images were built from, their immutable digests,
the update policy, and any hold. It is desired state, and only desired state —
what versions are *available* is discovered from registries and what is
*running* comes from the cluster, so neither is written here.

It is **machine-managed**. SaaS Fabric's Platform Management writes it and
rewrites it whole, so a hand edit survives as values but not as formatting.
Editing it by hand is the break-glass path and is expected to keep working: it
is how an environment is recovered when Fabric is the thing that is broken.

The file's header says enough to orient somebody who opens it. **This is the
contract**; the header deliberately does not try to become it.

### The fields

| | |
|---|---|
| `schemaVersion` | The shape of the document, `2` or `3`. A reader written against an older one refuses rather than half-understanding a field that has moved. Fabric writes back the version it read. |
| `environment` | Which environment this describes, checked against the path it was read from. |
| `managedRoots` | The only directories any `pinnedIn` may point into. See below. |
| `artifact.type` | What the component is published as. `oci`: images by role, a version eligible when every role's repository carries its tag and every image agrees on its commit. `helm`: a chart, pinned by chart version (Fabric reads it; `scripts/check.py` does not yet). `described` (schema 3 only): images by role, read through the component descriptor attached to the primary image (ADR 0026, application repository). |
| `artifact.primary` | `described` only: the role whose image carries the component descriptor. It must be one of the component's images. |
| `artifact.sourceRevision` | The commit every image was built from, verified against each image's `org.opencontainers.image.revision` before a version is eligible. The only place Git records where an artifact came from. |
| `artifact.images.<role>` | One image of the component: its repository and the digest asked for. A promotion changes the digests and nothing else about them. |
| `channel` | The release stream newer versions are drawn from. `preview` admits SemVer prereleases, which only an environment declaring `previewImages: allowed` may run. |
| `update` | `automatic` — the newest eligible version is selected without asking. `manual` — an update is surfaced and an operator chooses it. `locked` — nothing moves without changing the constraint itself. |
| `desired.version` | The version, **once**. Not repeated per image: three images claiming a version separately is three places for them to disagree, and disagreement is what makes a release unit incomplete rather than eligible. |
| `pinnedIn` | Which files pin the component's versions, and how each is rewritten. See below. |
| `hold` | Present while automatic advancement is paused. |

A `described` component's component descriptor digest is deliberately **not**
recorded here. A digest typed into this file by hand is a fact nothing proved,
and every break-glass edit of the version would then need one looked up. Fabric
re-reads the component descriptor on every advance and rollback, and names its
digest in the commit it writes.

### `hold` pauses advancement without changing policy

A rollback under an `automatic` policy should not quietly demote the component
to `manual` — the operator did not change what the environment should do in
general, they said *stay here until I say otherwise*. So `update` keeps saying
`automatic` and a `hold` appears beside it:

```yaml
update: automatic
hold:
  reason: rollback
  since: 2026-09-01T09:00:00Z
  note: preview.7 broke Secrets
```

Discovery keeps running and newer versions keep being reported as available;
desired state does not move until an operator clears the hold. The effective
state reads *Automatic — Paused*.

**It carries no version.** `desired.version` already is the held version, so a
break-glass edit that moves the version by hand leaves the hold correctly in
force rather than pointing at something nothing runs.

### `pinnedIn` is why this repository keeps its own layout

A component declares which files pin its versions, and the renderer that
rewrites each one — a closed list, never a caller-supplied path expression:

```yaml
pinnedIn:
  - renderer: kustomize-image
    path: applications/core/saas-fabric/overlays/lucentroot/kustomization.yaml
    image: runtime
```

Fabric may write this manifest and exactly the paths it declares, and nothing
else. That is what keeps the platform's directory layout *here* rather than
compiled into a Fabric release — these files can move without waiting for one.
When this repository eventually renders the overlays from this manifest rather
than beside it, the list empties and Fabric writes one file, with no change to
Fabric.

### `managedRoots` bounds what Fabric may touch at all

`pinnedIn` is trusted — it is desired state in the repository Fabric writes to
— and it is still worth bounding. A mistake in it would otherwise make Fabric a
confused deputy, editing `.github/workflows/` or a README because a trusted
document asked it to. `managedRoots` says which directories any `pinnedIn` may
point into, independently of any individual path.

Six rules apply to every declared path, and `scripts/check.py` and Fabric apply
the same six:

```text
repository-relative, never absolute
no traversal
under a managedRoot
a .yaml or .yml manifest
exists
and actually pins the image that declared it
```

That last one is deliberately enforced twice. This repository's CI proves the
manifest is coherent at the commit it ran on; Fabric applies it again against
whatever it actually read, which may be a state no CI has seen.

A `managedRoot` must end in `/`, may not be empty, and must be inside the
repository. Two of those are worth naming rather than merely enforcing:

- **empty** — every path starts with the empty string, so one blank entry would
  switch the whole guard off while still looking like a list of roots;
- **absolute** — `/` ends in a slash and is not empty, so it passes both other
  rules and would then admit every path on the machine. Fabric refuses an
  absolute path outright, which is the defence that matters; this rejects it
  too, because a contract permitting a root its only consumer will never accept
  describes something that cannot work.

`scripts/check.py` also holds the rest together: the rendered manifests must
match the version and digests asked for, and a prerelease version must not
appear in any other environment.

It is not configuration. `config/` says what an environment *is*; this says what
it is asked to run, which is why it sits beside that rather than inside it — the
same distinction the Git ref makes above.

Only LucentRoot has one today, because it is the only environment whose
component versions move often enough to be worth managing rather than reviewing.

## What a tenant's data may be placed on

`data-sources.yaml` is what an environment declares of the databases a
tenant's data may live on: which connector reaches each one, how that
connector is told to reach it, how strongly it isolates a tenant, where it
resides, and the pool and capability facts the runtime is configured with. It
is desired state, and only desired state — it does not place a tenant on
anything, and nothing here is published to the runtime yet. See ADR 0023,
*Data sources are environment desired state, and placement is recorded rather
than inferred*, in the application repository (`saas-fabric`); this file is
that decision's part 1.

It is **machine-managed**, the same way `components.yaml` beside it is. SaaS
Fabric's Platform Management writes it and rewrites it whole, so a hand edit
survives as values but not as formatting — including its header comment
block, which Fabric preserves on every rewrite. Editing it by hand is the same
break-glass path `components.yaml` has, and is expected to keep working. A
file that does not exist yet reads as an environment with nothing declared;
the first declaration creates it, header included, in one commit.

### The fields

Each entry is spelled exactly as the runtime wire spells `data-sources.json`'s
`DataSourceDocument` in the application repository — `snake_case`, unlike this
file's own `schemaVersion` / `environment` / `dataSources` envelope, which
stays `camelCase` like `components.yaml`. That is deliberate: the entry is
parsed with the wire's own type, so a field this file could accept that the
wire would refuse is not a shape this checker has to imagine — it is simply
wrong here too.

| | |
|---|---|
| `id` | A unique identifier for this data source: an ASCII letter, then letters, digits, hyphens or underscores, at most 63 bytes — the control plane's own rule. |
| `revision` | Bumped by Fabric on every change; a correction to one data source moves one number, and no tenant placed on it. |
| `connector` | The connector process id the runtime is configured with. |
| `connection` | `{kind: named, name}` — the connection that connector process already holds — or `{kind: secret, reference}`, a reference path into wherever secrets live. Never a value. |
| `placement` | One of `shared`, `dedicated`, `high_availability`, `regulated`, `development`, `ephemeral`. |
| `residency` | `{region, jurisdiction}` — `jurisdiction` optional. |
| `pool` | `{max_connections, idle_timeout_seconds, acquire_timeout_seconds}`, each `1` or more. May be omitted; Fabric's defaults are `20` / `300` / `5`. |
| `capabilities` | `{writable, accepts_new_tenants}`, both booleans. May be omitted; both default to `false`. |
| `discriminator` | `{column}` — the column every collection on this data source carries. Required when `placement` is `shared`, and refused on every other placement. |
| `labels` | A map of non-empty strings. May be omitted. |

### A shared data source needs a discriminator; no other placement may have one

ADR 0006, in the same application repository, makes the discriminator column
the only isolation a `shared` data source may serve, so `discriminator` is required
exactly when `placement: shared` and refused otherwise — never optional either
way. It is the one field on an entry that is not on the wire's own
`DataSource`: it belongs here because it is a fact about the database, not
about a tenant, and stating it once is what lets a shared source with no
column be refused before any tenant is placed on it.

### Nothing here is a credential

`connection` never carries a value. A `named` connection points at a
connection the connector process is already configured with; a `secret`
connection carries a `reference` — a path into wherever secrets live, not the
secret itself. `check.py` refuses a `connection` that carries any key beside
`kind` and `name`, or `kind` and `reference`, so a value cannot be smuggled in
beside the reference that is meant to be there.

## Where a tenant is placed

`placements.yaml` is the record of where each tenant's data lives: which data
source it was placed on, how it is isolated there, and when. It is not
desired state — nothing here is asked for, and nothing here decides anything.
It is written once, by the act that allocated the placement, and publication
copies it into the tenant binding without recomputing it — ADR 0007, in the
same application repository, is what that meets. See ADR 0023, *Data sources
are environment desired state, and placement is recorded rather than
inferred*, in the application repository (`saas-fabric`); this file is that
decision's part 2.

It is **machine-managed**, the same way `components.yaml` and
`data-sources.yaml` beside it are. SaaS Fabric writes it when a tenant is
placed, one commit per placement, and rewrites it whole — a hand edit
survives as values but not as formatting. Editing it by hand is the same
break-glass path the other two files have, and **an edit made that way is
honoured as written**: nothing here is recomputed to check it, because the
record *is* the fact. A file that does not exist yet reads as an environment
with nothing placed.

### The fields

Entries are a list, sorted by (`tenant`, `logical`) — there is no map key that
could disagree with either field the way a mapping key can drift from a field
repeated inside its value.

| | |
|---|---|
| `tenant` | The tenant this placement belongs to, a DNS-label-like identifier. |
| `logical` | The logical data source this placement fills — `primary`, `audit`. |
| `data_source` | The id of a data source declared in this environment's `data-sources.yaml`. |
| `isolation` | `{kind: database}`, `{kind: schema, schema}`, or `{kind: discriminator, column, value}` — exactly those keys for that `kind`, spelled as the runtime wire's `IsolationModelDocument`. |
| `placed_at` | When the placement was recorded, RFC 3339. |

### A placement's isolation must agree with its data source

`isolation.kind` is `discriminator` exactly when `data_source` names a
`shared` data source, and then `isolation.column` must be that data source's
own `discriminator.column` — the two are stating the same fact from two
files, and `check.py` refuses them for disagreeing. A `dedicated` data source,
or any other non-`shared` placement class, serves one tenant, so at most one
placement naming it may carry a non-`discriminator` isolation. On a `shared`
data source, no two placements may carry the same `discriminator.value`,
since that value is what a query filters the collection on.

### A dangling reference is refused, not ignored

`data_source` must name a data source this environment declares. If
`data-sources.yaml` does not exist for this environment, every placement here
is dangling by construction, and `check.py` says so — a tenant cannot be
recorded as placed on a database this environment has never declared, even
under break-glass.

## Per-application overrides

`config/<application>.yaml` is a Helm values file, read directly from Git by
Argo CD as a second values source on top of the application's shared
`values.yaml`. It should contain only real environmental differences: replica
counts, storage classes, hostnames, resource sizing.

Every Helm-sourced application an environment runs has a file here, even when
it has nothing to say — then the file says so and holds `{}`. Argo CD reads
these with `ignoreMissingValueFiles`, so a missing file is not an error: the
shared values render alone, silently. That is harmless where nothing differs
and serious where something must — OpenBao without its environment's
`sealStanza` comes up Shamir-sealed instead of auto-unsealing. A file that is
always present makes "nothing differs" a statement rather than an accident,
and `scripts/check_instance.py` fails an environment that lacks one. An
application the environment does not run needs none: production has no
`perses.yaml` because it does not deploy Perses yet.

## What must not go here

Do not copy an application's full configuration into each environment and change
a few lines. This shape is what this repository is structured to avoid:

```text
environments/
  lucentroot/
    keycloak/
    perses/
    openbao/
  production/
    keycloak/
    perses/
    openbao/
```

An application needing genuinely *structural* differences per environment — not
just different values — is the exception, and it is expressed as a Kustomize
overlay inside the application's own directory, where the rest of its definition
lives. See
[`applications/core/saas-fabric/overlays`](../applications/core/saas-fabric/overlays/).

## Which applications an environment runs

`kustomization.yaml` lists what this environment reconciles, and binds it to
the source above. Core and [`argocd/runtime`](../argocd/runtime/) are always included.
The `catalogue` tier is one line, and omitting it yields a complete platform:

| Environment | `applications/core` | operator plane | `applications/catalogue` |
|---|---|---|---|
| LucentRoot | yes | yes | yes |
| Production | yes | no — no tailnet yet | no |

**Enablement is independent of what a service is.** Perses is the same platform
service in both environments; LucentRoot deploys it and production does not yet.
A service does not change architectural type by being switched on somewhere.

### LucentRoot dogfoods the platform

Its purpose is not only to prove that mandatory dependencies start. It exists to
exercise the services SaaS Fabric expects to manage, which is why it enables
things production does not:

```text
LucentRoot
  Envoy Gateway      CloudNativePG      OpenBao
  External Secrets   Keycloak           OpenTelemetry
  Perses             SaaS Fabric
  OpenFGA    [when adopted]
  Superset   [when adopted]
  Airflow    [when adopted]
```

The bracketed three are not enabled to satisfy that list. Each still has to
solve its deployment contract first — see
[docs/platform-services.md](../docs/platform-services.md#the-register).

The operator plane is `applications/core/tailscale` and
`applications/core/operator-access`. Both are core, but an environment without a
tailnet cannot run them, so they are listed by each environment rather than by
`applications/core/kustomization.yaml`. See
[docs/architecture.md](../docs/architecture.md#exposure-planes).

## Adding an environment

The structure supports a third environment without reorganisation. See
[docs/adding-an-application.md](../docs/adding-an-application.md#adding-an-environment).

An environment belonging to another organisation's instance lives in that
organisation's repository, not here. See [docs/instances.md](../docs/instances.md).

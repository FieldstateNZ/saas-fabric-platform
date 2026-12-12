# Releases

There are two versions in this system and they must not be confused.

| | What it versions | Where it is pinned |
|---|---|---|
| **Application version** | one deployed component | `targetRevision` in an `application.yaml`, e.g. Keycloak chart `7.3.0` |
| **Platform version** | the entire platform definition, as a composition | a Git tag on this repository, e.g. `v0.3.0` |

A third file records *where* a component version came from — see
[what an environment currently runs](../environments/README.md#what-an-environment-currently-runs).

A platform release says *these versions of these components, configured this
way, worked together*. That is the thing production runs.

## What each environment follows

| Environment | Follows | Moves when |
|---|---|---|
| LucentRoot | `refs/heads/main` | a pull request merges |
| Production | `refs/heads/production` | that branch is fast-forwarded to a release tag's commit |

LucentRoot is the environment that may run a **preview** of a component — an
integration candidate rather than a release, such as
`saas-fabric 0.3.0-preview.42`. Production may not. That is declared, not
inferred — see [Preview images](#preview-images).

Production follows a branch, but that branch is not a development stream. It
only ever moves to a commit that carries a release tag, so what production runs
is always an explicitly promoted, known composition — while promoting one stays
a Git operation.

### Why a branch rather than the tag itself

Argo CD cannot follow a tag that changes. Pointing production at `v0.2.0` means
promotion has to rewrite the Application in the cluster, which puts `kubectl` on
the normal release path and makes the cluster, not Git, the record of what is
deployed.

Pointing production at a branch that is only ever fast-forwarded to a tagged
commit keeps both properties: an explicit human promotion decision, and a
cluster that follows Git without being poked.

`kubectl` remains for three things: initial bootstrap, disaster recovery, and
deliberate break-glass work. It is not part of a normal release.

The promotion guarantee is only as strong as the branch, so `production` must be
protected before any cluster follows it — see
[Initialising production](#initialising-production).

## Preview images

Whether an environment may run a SemVer prerelease image is part of its
environment contract, `previewImages` in `config/platform.yaml`:

| | `previewImages` |
|---|---|
| LucentRoot | `allowed` |
| Production | `refused` |

It is set per environment of each instance, so another organisation decides
for its own: a development environment that dogfoods Fabric previews says
`allowed`, its production says `refused`. Nothing defaults it — an environment
that has not said is refused by `scripts/check.py` until it does.

`scripts/check.py` fails if, anywhere `previewImages` is not `allowed`:

- a version carrying a SemVer prerelease part renders, for any component an
  environment's `components.yaml` manages; or
- that environment's own `components.yaml` asks for a prerelease version, or
  puts a component on the `preview` channel — which would let Fabric select one
  automatically before any render shows it.

So promoting a preview into production is not a one-line edit that renders,
validates and deploys. These checks run in this repository's CI over this
repository's environments; an instance repository elsewhere gets the same
guarantee only by running them over its own — see
[instances.md](instances.md#what-an-instance-gets-checked).

## Initialising production

`refs/heads/production` does not exist yet, and is deliberately not created by
the pull request that introduces this repository: there is no released platform
commit to point it at. It is created once, when the first release is cut.

Everything below assumes it exists. `git checkout production` fails until it
does, so do this first.

### 1. Cut the first release

Follow [Cutting a release](#cutting-a-release) as far as tagging. That produces
the commit the branch will start from.

### 2. Create the branch at that commit

```bash
git branch production v0.1.0
git push origin production
```

### 3. Protect it before bootstrapping production

`refs/heads/production` is the record of what production runs, and the
promotion guarantee is only as strong as the branch. Before any cluster is
pointed at it, configure branch protection so that it:

- cannot be pushed to directly — promotion goes through a pull request or an
  explicitly authorised fast-forward;
- cannot be force-pushed without review;
- never receives commits of its own. Every commit on `production` must already
  be on `main`.

Only then bootstrap the production cluster, as described in
[bootstrap.md](bootstrap.md#5-create-the-production-branch).

From that point the branch only ever moves by the process below.

## The lifecycle

```text
feature branch
      ↓
pull request              CI renders every manifest; invalid output blocks merge
      ↓
main
      ↓
LucentRoot reconciliation automatic, within minutes
      ↓
validation / dogfooding   the part that takes real time
      ↓
Git tag vX.Y.Z            an explicit decision
      ↓
advance refs/heads/production to that commit
      ↓
production Argo CD sees the change and reconciles automatically
```

Not every commit on `main` becomes a release. A release is a judgement that a
composition is good, not a build artefact.

## Cutting a release

### 1. Confirm LucentRoot is actually running it

```bash
kubectl -n argocd get applications
```

Every Application `Synced` and `Healthy`, on the commit being released. An
application that has been Degraded and self-healed repeatedly is not validated.

Note that `saas-fabric` reports Healthy with zero replicas. That is
reconciliation working, not the application running — see
[the application's README](../applications/core/saas-fabric/README.md).

Check what LucentRoot actually has of SaaS Fabric, and where it came from:

```bash
cat environments/lucentroot/components.yaml
```

### 2. Tag the commit

```bash
git checkout main && git pull
git tag -a v0.3.0 -m "Platform v0.3.0"
git push origin v0.3.0
```

Use semantic versioning against the platform as a whole:

| Bump | Means |
|---|---|
| major | a breaking change to the platform contract — a namespace moves, a secret interface changes, an environment needs manual intervention |
| minor | a new capability, or a component upgrade with new behaviour |
| patch | fixes and configuration corrections with no interface change |

### 3. Promote by advancing the production branch

```bash
git checkout production && git pull
git merge --ff-only v0.3.0
git push origin production
```

If `git checkout production` fails, the branch has not been created yet — see
[Initialising production](#initialising-production).

`--ff-only` is the safety property, not a stylistic choice: it guarantees
production only ever moves forward along `main`'s history, and fails loudly if
someone has committed to `production` directly.

Where the branch is protected against direct pushes, do this as a pull request
from the tagged commit into `production` and merge it. Same effect, with a
review record.

### 4. Watch it land

```bash
kubectl -n argocd get applications -w
```

Argo CD picks up the branch change on its next poll — a few minutes at most, or
immediately with a webhook. Waves then apply in order. No `kubectl apply` is
involved.

## Rolling back

Rollback is selecting a known composition, not reverting commits under a live
cluster. There are two ways to select one, and the second is the direction this
platform expects to settle on.

### Moving the branch backwards

```bash
git push --force-with-lease origin v0.2.0^{commit}:refs/heads/production
```

`--force-with-lease` refuses if someone else moved the branch since you last
fetched. This is fast, and it is the only option if `main` itself is in a state
you cannot release from.

It is also an ugly operational primitive: it needs an exception to the branch
protection above, and a force push is a poor thing to have in a runbook that
gets used under pressure.

### Rolling forward instead — preferred once operational

Revert on `main`, tag the result, and promote it like any other release:

```text
revert the change on main  →  v0.3.1  →  fast-forward production
```

`v0.3.1` restores the known-good composition by moving forward, so branch
protection stays intact, no force push is involved, and the history of what
production ran stays append-only and readable.

This costs one extra release cycle. Once the platform is carrying real traffic
that is the better trade, and the backwards path becomes a genuine break-glass
operation rather than the documented default.

Two caveats apply to either route:

- **Data does not roll back.** A database schema migrated by a newer Keycloak is
  not undone by pointing at an older one. Treat any release containing a
  Keycloak major upgrade as forward-only.
- **Protected resources do not roll back either.** Resources marked
  `Prune=false` are not removed by returning to a revision that predates them.

## Hotfixes

Same path, shortened, never skipped: fix on a branch, merge to `main`, confirm
LucentRoot, tag a patch version, fast-forward `production`. Applying a change
directly to production makes the cluster disagree with Git, and `selfHeal: true`
will revert it anyway.

## Changing the ref an environment follows

The ref is part of an environment's Argo binding, not its runtime configuration.
It appears in exactly one file per environment, read by both the environment's
kustomization and its bootstrap:

```text
environments/<environment>/source/source.yaml
```

Changing it is a change to how a cluster is bootstrapped, so it takes effect for
child Applications on the next reconciliation and for the root Application when
the bootstrap set is re-applied. It is not something a normal release touches,
and it is the only thing left that a re-apply is needed for.

## Releases other instances consume

A release tag is also what another organisation's instance repository pins —
see [instances.md](instances.md). That gives a tag two audiences, and one rule
both rely on:

- **A tag is immutable.** Never moved, never deleted, never force-pushed. An
  instance that built `v0.1.0` yesterday must build the same thing today; a
  mistake is fixed by the next patch release.
- **The version speaks to the instance contract too.** A change an instance
  repository must make to keep working — a renamed or removed file in an
  environment's layout, a binding key, a `PLACEHOLDER` the binding no longer
  fills, a base an instance overlay builds on that is renamed or restructured,
  a namespace that moves — is a **major** bump (before `1.0.0`, a **minor**
  one, and its release notes say what to change). Additions an instance may
  ignore are minor; fixes are patch.
- **Release notes name the change an instance makes.** At most a few lines:
  what moved, and the edit that follows it.

### The first release: `v0.1.0`

No tag exists yet. The first is proposed as `v0.1.0`: the composition LucentRoot
runs once the change that made these definitions consumable (the source
binding, the `instance-repository` component and the `previewImages` contract)
has merged and LucentRoot has reconciled it. It is also the tag
[Initialising production](#initialising-production) creates the `production`
branch from.

**Tag `v0.1.0` only after LucentRoot is `Synced` and `Healthy` on the merge
commit itself** — every Application, as in
[Cutting a release](#cutting-a-release), step 1, with the root Application's
sync revision equal to that commit. A tag is immutable and other instances
build from it, so it must name a composition that has actually run.

Cutting it is [Cutting a release](#cutting-a-release), step 2:

```bash
git checkout main && git pull
git tag -a v0.1.0 -m "Platform v0.1.0"
git push origin v0.1.0
```

Until it exists, an instance pinned to `v0.1.0` cannot build: Argo CD and
`kubectl apply -k` both fail to fetch the ref, loudly, and nothing is applied.

# WorkSpec S1: offline owner interface

This is the inert S1 from [WorkSpec #522](https://github.com/FieldstateNZ/workspec/pull/522),
head `375c6ae2d52a7e51116d81f23e8705cac899443b`, and the first offline step of the
[LucentRoot plan](https://chatgpt.com/space/page_ec066f9eb6e081919929530366e9bfc1).
Client desired state and client OpenTofu own the future workload and database.
The platform's `check_no_client_resources` boundary is unchanged.

**Never apply these files.** No Kustomization, Application, ApplicationSet,
namespace, route, secret, generator or grant is added to the live graph.
`composition.yaml` explicitly says offline and synthetic. All image digests,
the source revision and the checkpoint receipt are invented, not published or
observed artifacts. The PostgreSQL image is a synthetic digest representing
major 16; no claim about actual image contents or compatibility is made.

`contracts/workspec-component.yaml` records the proposed component owner
interface. It is a bounded S1 shape, not an adopted ADR 0026 schema or a
provisioning implementation. It includes stores, retention, environment/secret
requirements, the single writer boundary and the three causal release steps.
This is separate from Fabric runtime/NDC readiness fixtures and platform #74's
generic NDC proposal; it has no Fabric connectors or data sources.

| File | Intended future client-layer step | Gate |
|---|---|---|
| `checkpoint.yaml` | A: retained app-owned CNPG Cluster and git/checkpoint PVCs at wave 0, checkpoint Job at wave 5 | Runtime already stopped and observed absent; checkpoint Job must independently prove ownership and zero other DB sessions |
| `composition.yaml` checkpoint binding | B: receipt observed between separate applies | S1's receipt is explicitly synthetic; it cannot authorize migration |
| `migration.yaml` | C: plain migration Job at wave 10, Deployment at wave 20 | Init container verifies bound id, SHA256SUMS hash and artifact hashes; Job Complete plus full ledgers; runtime stays at zero |

These are separate applies in one client-owned provisioning scope. Waves
between sibling Applications are insufficient. S1 checks their declarations;
S3 must implement and prove the gates, including PostgreSQL health before the
checkpoint and migration. A Job exit code alone cannot prove complete ledgers.
A future OpenTofu implementation must explicitly wait; annotations alone do
not impose ordering on OpenTofu.

The runtime uses the image's default ownership entrypoint with no command or
argument override, `Recreate`, its own git PVC and database URI secret reference,
readiness `/api/healthz` and TCP liveness. The checkpoint executable path
`/usr/local/bin/workspec-checkpoint` is a proposed owner interface, **not a
verified available binary**. Its implementation and acceptance belong to
saas-fabric #120: inherited flock on the stable `.owner` inode, zero competing
database sessions, complete ledgers and artifact hashes, excluding `.owner`
from the archive. WorkSpec #523/P1 must prove the runtime ownership boundary.

`workspec-db-app/uri` and the `workspec-boot` keys are references only. No
credential or generator is included. The descriptor requires client-generated
boot keys, retained and never refreshed or recreated; External Secrets
recreation behavior and key format remain unverified. No staging or shared
platform database or key may be reused. A checkpoint volume is sensitive and
is not an off-host backup.

Run the same entry point as CI:

```bash
./scripts/validate.sh
```

It renders and validates the real platform environments, schema-validates the
six synthetic Kubernetes resource shapes, runs the focused refusal tests with
the rest of the suite, and checks that the fixture stays outside every source
reference and actual environment render. The older runtime-readiness `Inert`
tests also cover both `fixtures/` and `contracts/`. A focused check is:

```bash
python3 scripts/workspec_contract.py
python3 -m unittest discover -s scripts -p 'test_workspec_contract.py'
```

Remaining dependency checklist (no work dispatched here):

- S2: reconcile #521 with #523/#524; obtain a tested immutable runtime/migration
  pair from one revision with OCI revision labels, ownership entrypoint and
  checkpoint tooling. Publication and registry access require their own authority.
- H11: keep every WorkSpec main merge held until an existing authorized operator
  supplies the redacted remote source/branch/automatic-trigger/PRE_DEPLOY receipt.
- S3: separately review client provisioning, observed stopped-runtime/checkpoint
  receipts, complete migration ledgers, pull access, retained key generation,
  restore/backup evidence and exact namespace/database/image/grant packet.
  Apply/sync, credentials, grants, routes and scaling remain separately held.
- Before activation: real image/entrypoint checks, actual cluster health and
  synthetic browser/API sign-in, persistence, isolation and recovery evidence.

No live preflight, cluster/registry write, migration, publication, LucentRoot
sync, production/canary access or DigitalOcean access is part of S1.

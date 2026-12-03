#!/usr/bin/env python3
"""Bounded, offline S1 owner interface; not a client provisioner or receipt verifier.

The manifests illustrate what a future client-layer apply must produce. They
must never enter this repository's platform GitOps graph. No cluster is used.
"""
from __future__ import annotations

import re
import sys
from urllib.parse import unquote, urlparse
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / 'fixtures/workspec-trial'
RETAIN = 'Prune=false,Delete=false'
SHA = re.compile(r'[0-9a-f]{40}')
VERIFY = '''set -eu
cd "/var/lib/workspec/checkpoints/$CHECKPOINT_ID"
printf '%s  SHA256SUMS\\n' "$CHECKPOINT_SHA256SUMS" | sha256sum -c -
sha256sum -c SHA256SUMS
'''
SECRET_KEYS = ['SESSION_SECRET', 'OAUTH_COOKIE_KEY_1', 'OAUTH_COOKIE_KEY_2', 'WORKSPEC_ENCRYPTION_KEY']


def digest_pinned_reference(reference: object, repository: str) -> bool:
    """Accept only this repository and one lowercase SHA-256 digest.

    Bound the input before parsing; no general repository grammar is needed
    for the three exact image repositories this contract supports.
    """
    prefix = repository + '@sha256:'
    if not isinstance(reference, str) or len(reference) != len(prefix) + 64:
        return False
    name, separator, digest = reference.partition('@sha256:')
    return (name == repository and separator == '@sha256:' and len(digest) == 64
            and all(character in '0123456789abcdef' for character in digest))


def load(root: Path = ROOT) -> tuple[dict, dict, dict[str, list[dict]]]:
    fixture = root / 'fixtures/workspec-trial'
    return (
        yaml.safe_load((root / 'contracts/workspec-component.yaml').read_text()),
        yaml.safe_load((fixture / 'composition.yaml').read_text()),
        {step: list(yaml.safe_load_all((fixture / f'{step}.yaml').read_text()))
         for step in ('checkpoint', 'migration')},
    )


def evaluate(contract: dict, composition: dict, steps: dict[str, list[dict]]) -> list[str]:
    problems = []

    def require(ok: bool, message: str) -> None:
        if not ok:
            problems.append('workspec S1: ' + message)

    # This checker deliberately supports one proposed component, not arbitrary
    # ADR 0026 descriptors. Unsupported structures fail closed at the boundary.
    try:
        require(set(contract) == {'schemaVersion', 'component', 'status', 'owner', 'images', 'stores',
                                 'ordering', 'ownership', 'secrets', 'activation'}, 'unsupported descriptor keys')
        require(contract['schemaVersion'] == 1 and contract['component'] == 'workspec'
                and contract['status'] == 'proposed-offline'
                and contract['owner'] == 'client-layer-opentofu', 'unsupported descriptor or owner')
        require(contract['images'] == {
            'runtime': 'ghcr.io/fieldstatenz/workspec', 'migration': 'ghcr.io/fieldstatenz/workspec-migrate',
            'sourceRevision': 'same-full-git-sha', 'postgresMajor': 16}, 'unsupported image contract')
        require(contract['stores'] == {'database': 'workspec-db', 'git': 'workspec-git',
                                      'checkpoints': 'workspec-checkpoints', 'retention': RETAIN},
                'stores must be app-owned and retained')
        require(contract['ordering'] == {'scope': 'one-client-apply', 'checkpoint': 5, 'migration': 10,
                                        'runtime': 20, 'receipt': 'observed-between-separate-applies',
                                        'migrationGate': 'plain-job-complete-and-complete-ledgers'},
                'checkpoint, migration and runtime ordering contract changed')
        require(contract['ownership'] == {'runtimeEntrypoint': 'image-default-with-inherited-flock',
                                         'replicas': 0, 'strategy': 'Recreate',
                                         'ownerFile': '/var/lib/workspec/git/.owner',
                                         'checkpointExcludesOwnerFile': True}, 'unsupported ownership contract')
        require(contract['secrets'] == {'required': SECRET_KEYS, 'source': 'client-generated-never-staging',
                                       'generatorRefreshInterval': '0', 'creationPolicy': 'Orphan',
                                       'retention': RETAIN, 'recreate': False},
                'generated secrets must be retained, never refreshed or recreated')
        require(contract['activation'] == 'held-S3-and-separate-scale-approval', 'activation is held')
        require(set(composition) == {'schemaVersion', 'component', 'namespace', 'synthetic', 'offline',
                                    'images', 'checkpoint', 'apply'}, 'unsupported composition keys')
        require(composition['schemaVersion'] == 1 and composition['component'] == 'workspec',
                'unsupported composition')
        require(composition['synthetic'] is True and composition['offline'] is True, 'fixture must stay offline')
        namespace = composition['namespace']
        require(namespace == 'client-workspec-trial', 'fixture must use client-workspec-trial')
        images = composition['images']
        require(set(images) == {'runtime', 'migration'}, 'exactly runtime and migration images required')
        for role in ('runtime', 'migration'):
            pair = images[role]
            require(set(pair) == {'reference', 'revision'}, f'{role}: unsupported image pair')
            require(digest_pinned_reference(pair['reference'], contract['images'][role]),
                    f'{role}: image must be digest pinned')
            require(bool(SHA.fullmatch(pair['revision'])), f'{role}: full source revision required')
        revision = images['runtime']['revision']
        require(revision == images['migration']['revision'], 'image pair must share source revision')
        bound = composition['checkpoint']
        require(set(bound) == {'id', 'sha256sums', 'receipt'}, 'unsupported checkpoint binding')
        require(bool(re.fullmatch(re.escape(revision[:12]) + r'-[0-9]{8}T[0-9]{6}Z', bound['id'])),
                'checkpoint id must bind this revision')
        require(bool(re.fullmatch(r'[0-9a-f]{64}', bound['sha256sums'])), 'checkpoint SHA256SUMS hash required')
        require(bound['receipt'] == 'synthetic-not-observed', 'S1 cannot claim an observed receipt')
        require(type(composition['apply']) is int and composition['apply'] > 0, 'positive apply counter required')
        suffix = f"{revision[:12]}-{composition['apply']}"
        require(set(steps) == {'checkpoint', 'migration'}, 'separate checkpoint and migration applies required')
        expected = {
            'checkpoint': [('Cluster', 'workspec-db'), ('PersistentVolumeClaim', 'workspec-git'),
                           ('PersistentVolumeClaim', 'workspec-checkpoints'), ('Job', 'workspec-checkpoint-' + suffix)],
            'migration': [('Job', 'workspec-migrate-' + suffix), ('Deployment', 'workspec-enterprise')],
        }
        for step, identities in expected.items():
            documents = steps[step]
            require([(d['kind'], d['metadata']['name']) for d in documents] == identities,
                    f'{step}: unsupported resource set or apply ordering')
            for doc in documents:
                require(set(doc) == {'apiVersion', 'kind', 'metadata', 'spec'}, 'unsupported resource fields')
                md = doc['metadata']
                require(set(md) == {'name', 'namespace', 'annotations'}, 'unsupported resource metadata or labels')
                require(md['namespace'] == namespace, 'all resources must belong to the client namespace')
                require('argocd.argoproj.io/hook' not in md['annotations'], 'plain Jobs required; hooks cannot gate health')
                wave = {'Cluster': 0, 'PersistentVolumeClaim': 0, 'Deployment': 20}.get(doc['kind'])
                if wave is None:
                    wave = 5 if step == 'checkpoint' else 10
                expected_annotations = {'argocd.argoproj.io/sync-wave': str(wave)}
                if doc['kind'] in ('Cluster', 'PersistentVolumeClaim'):
                    expected_annotations['argocd.argoproj.io/sync-options'] = RETAIN
                if step == 'checkpoint' and doc['kind'] == 'Job':
                    expected_annotations['workspec.fieldstate.nz/runtime-observed-stopped'] = 'required-before-apply'
                require(md['annotations'] == expected_annotations, 'ordering, retention or stopped-runtime gate changed')
        cluster, git, checkpoints, capture = steps['checkpoint']
        migrate, runtime = steps['migration']
        require(cluster['apiVersion'] == 'postgresql.cnpg.io/v1', 'CloudNativePG database required')
        db = cluster['spec']
        require(set(db) == {'instances', 'imageName', 'enableSuperuserAccess', 'bootstrap', 'storage'},
                'database must not restore, clone or reference a shared database')
        require(db['instances'] == 1 and db['enableSuperuserAccess'] is False
                and db['bootstrap'] == {'initdb': {'database': 'workspec', 'owner': 'workspec'}},
                'one disposable app-owned PostgreSQL required')
        require(digest_pinned_reference(db['imageName'], 'ghcr.io/cloudnative-pg/postgresql'),
                'PostgreSQL image must be digest pinned')
        require(db['storage'] == {'size': '1Gi', 'storageClass': 'local-path'}, 'unsupported database storage')
        for claim in (git, checkpoints):
            require(claim['apiVersion'] == 'v1' and claim['spec'] == {
                'accessModes': ['ReadWriteOnce'], 'storageClassName': 'local-path',
                'resources': {'requests': {'storage': '1Gi'}}}, 'retained fresh RWO storage required')
        volumes = [{'name': 'git', 'persistentVolumeClaim': {'claimName': 'workspec-git'}},
                   {'name': 'checkpoints', 'persistentVolumeClaim': {'claimName': 'workspec-checkpoints'}}]
        mounts = [{'name': 'git', 'mountPath': '/var/lib/workspec/git'},
                  {'name': 'checkpoints', 'mountPath': '/var/lib/workspec/checkpoints'}]
        database_env = {'name': 'DATABASE_URL', 'valueFrom': {'secretKeyRef': {'name': 'workspec-db-app', 'key': 'uri'}}}
        for job, name in ((capture, 'checkpoint'), (migrate, 'migrate')):
            require(job['apiVersion'] == 'batch/v1', 'plain batch Job required')
            spec = job['spec']
            require(set(spec) == {'backoffLimit', 'parallelism', 'completions', 'activeDeadlineSeconds', 'template'}
                    and all(type(spec[k]) is int and spec[k] == v for k, v in {
                        'backoffLimit': 0, 'parallelism': 1, 'completions': 1, 'activeDeadlineSeconds': 900}.items()),
                    'migration/checkpoint must run once, fail closed and have a deadline')
            require(spec['template']['metadata'] == {'labels': {'app.kubernetes.io/name': 'workspec-maintenance',
                                                            'org.opencontainers.image.revision': revision}},
                    'unsupported maintenance pod metadata')
            pod = spec['template']['spec']
            require(set(pod) == ({'restartPolicy', 'containers', 'volumes', 'initContainers'} if name == 'migrate'
                                 else {'restartPolicy', 'containers', 'volumes'}), 'unsupported maintenance pod fields')
            require(pod['restartPolicy'] == 'Never' and pod['volumes'] == volumes,
                    'maintenance must use only app-owned stores and never restart')
            expected_container = {'name': name, 'image': images['migration']['reference'],
                                  'env': [database_env], 'volumeMounts': mounts}
            if name == 'checkpoint':
                expected_container.update(command=['/usr/local/bin/workspec-checkpoint'], args=[bound['id']])
            require(pod['containers'] == [expected_container], 'maintenance image, entrypoint, database or stores changed')
        require(migrate['spec']['template']['spec']['initContainers'] == [{
            'name': 'verify-checkpoint', 'image': images['migration']['reference'], 'command': ['/bin/sh', '-ec'],
            'args': [VERIFY], 'env': [{'name': 'CHECKPOINT_ID', 'value': bound['id']},
                                     {'name': 'CHECKPOINT_SHA256SUMS', 'value': bound['sha256sums']}],
            'volumeMounts': [dict(mounts[1], readOnly=True)]}],
            'migration requires the bound checkpoint and SHA256SUMS verification before its entrypoint')
        require(runtime['apiVersion'] == 'apps/v1', 'Deployment required')
        spec = runtime['spec']
        require(set(spec) == {'replicas', 'strategy', 'selector', 'template'}, 'unsupported runtime fields')
        require(type(spec['replicas']) is int and spec['replicas'] == 0, 'offline fixture requires zero replicas')
        require(spec['strategy'] == {'type': 'Recreate'}, 'single writer requires Recreate')
        require(spec['selector'] == {'matchLabels': {'app.kubernetes.io/name': 'workspec-enterprise'}},
                'unsupported runtime selector')
        require(spec['template']['metadata'] == {'labels': {
            'app.kubernetes.io/name': 'workspec-enterprise', 'org.opencontainers.image.revision': revision}},
            'runtime pod must carry the paired source revision')
        pod = spec['template']['spec']
        require(set(pod) == {'containers', 'volumes'} and pod['volumes'] == [volumes[0]],
                'runtime may mount only its app-owned git store; no init/sidecar writers')
        env = [{'name': k, 'value': v} for k, v in {
            'NODE_ENV': 'production', 'PORT': '8080', 'EDITION': 'ENTERPRISE',
            **{k: 'https://workspec.example.invalid' for k in
               ('APP_URL', 'PUBLIC_BASE_URL', 'OAUTH_ISSUER', 'PUBLIC_API_URL', 'EXTRA_ORIGINS')},
            'WORKSPEC_GIT_DIR': '/var/lib/workspec/git', 'WORKSPEC_VERSION': revision, 'LOG_LEVEL': 'info'}.items()]
        env += [database_env] + [{'name': k, 'valueFrom': {'secretKeyRef': {'name': 'workspec-boot', 'key': k}}}
                                 for k in SECRET_KEYS]
        require(pod['containers'] == [{
            'name': 'workspec', 'image': images['runtime']['reference'], 'env': env,
            'ports': [{'containerPort': 8080}], 'readinessProbe': {'httpGet': {'path': '/api/healthz', 'port': 8080}},
            'livenessProbe': {'tcpSocket': {'port': 8080}}, 'volumeMounts': [mounts[0]]}],
            'runtime must use image ownership entrypoint, paired image, app DB, boot refs and safe probes')
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        problems.append('workspec S1: unsupported or missing structure; refusing incomplete composition')
    return problems


def offline_problems(root: Path, render: Path | None = None) -> list[str]:
    """Reject source edges into inert trees, including ApplicationSet templates.

    Scan source declarations everywhere, not only today's reachable roots. The
    existing runtime-readiness Inert test shares this policy for fixtures/ and
    contracts/. Check the actual render as a second boundary.
    """
    problems = []
    inert = [(root / d).resolve() for d in ('fixtures', 'contracts')]

    def edge(base: Path, value: str, where: Path) -> None:
        if not isinstance(value, str):
            return
        decoded = unquote(value)
        # Kustomize may name a Git URL rather than a filesystem path. Remote
        # inclusion of these offline trees is equally forbidden.
        remote_path = urlparse(decoded).path
        if '://' in decoded and any(part in ('fixtures', 'contracts') for part in Path(remote_path).parts):
            problems.append(f'workspec S1: {where.relative_to(root)} reaches inert path {value}')
            return
        target = (base / decoded).resolve()
        if any(target == p or p in target.parents for p in inert):
            problems.append(f'workspec S1: {where.relative_to(root)} reaches inert path {value}')

    def sources(value, where):
        if isinstance(value, dict):
            # Covers Application and ApplicationSet source and sources fields,
            # including nested templates. paths in Helm sources are checked too.
            for key, item in value.items():
                if key == 'path' and isinstance(item, str):
                    edge(root, item, where)
                sources(item, where)
        elif isinstance(value, list):
            for item in value:
                sources(item, where)

    for path in sorted(root.rglob('*')):
        rel = path.relative_to(root)
        if not path.is_file() or (path.suffix not in ('.yaml', '.yml') and path.name != 'Kustomization') or any(
                p == '.git' or p.startswith('.render') for p in rel.parts):
            continue
        for doc in yaml.safe_load_all(path.read_text()):
            if not isinstance(doc, dict):
                continue
            if doc.get('kind') in ('Application', 'ApplicationSet'):
                sources(doc.get('spec'), path)
            if doc.get('kind') in ('Kustomization', 'Component') or path.name in ('kustomization.yaml', 'kustomization.yml', 'Kustomization'):
                for key in ('resources', 'bases', 'components', 'patchesStrategicMerge', 'transformers',
                            'generators', 'configurations', 'crds'):
                    for entry in doc.get(key) or []:
                        edge(path.parent, entry, path)
                for entry in doc.get('patches', []) + doc.get('patchesJson6902', []):
                    if isinstance(entry, dict) and 'path' in entry:
                        edge(path.parent, entry['path'], path)
                for replacement in doc.get('replacements', []):
                    if isinstance(replacement, dict) and 'path' in replacement:
                        edge(path.parent, replacement['path'], path)
                if isinstance(doc.get('openapi'), dict) and 'path' in doc['openapi']:
                    edge(path.parent, doc['openapi']['path'], path)
                for chart in doc.get('helmCharts', []):
                    for value in ([chart['valuesFile']] if chart.get('valuesFile') else []) + chart.get('additionalValuesFiles', []):
                        edge(path.parent, value, path)
                for generator in doc.get('configMapGenerator', []) + doc.get('secretGenerator', []):
                    for entry in generator.get('files', []) + generator.get('envs', []):
                        edge(path.parent, entry.split('=', 1)[-1], path)
    if render is not None:
        for path in render.rglob('*.yaml'):
            for doc in yaml.safe_load_all(path.read_text()):
                if not isinstance(doc, dict):
                    continue
                md = doc.get('metadata') or {}
                if md.get('namespace') == 'client-workspec-trial' or str(md.get('name', '')).startswith('workspec-'):
                    problems.append(f'workspec S1: trial resource reached real render: {path}')
    return problems


def check(root: Path = ROOT, render: Path | None = None) -> list[str]:
    try:
        return evaluate(*load(root)) + offline_problems(root, render)
    except (OSError, yaml.YAMLError) as error:
        return [f'workspec S1: cannot read offline contract: {error}']


if __name__ == '__main__':
    errors = check()
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        sys.exit(1)
    if sys.argv[1:] == ['--manifests']:
        _, _, stages = load()
        print(yaml.safe_dump_all([doc for docs in stages.values() for doc in docs], sort_keys=False), end='')
    else:
        print('WorkSpec S1 is valid and offline; no receipt, image contents or live readiness verified.')

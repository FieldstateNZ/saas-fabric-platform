"""S1 acceptance/refusal cases against the actual offline fixture and entry points."""
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

import workspec_contract as s1


class ImageDigestFormat(unittest.TestCase):
    REPOSITORIES = ('ghcr.io/fieldstatenz/workspec', 'ghcr.io/fieldstatenz/workspec-migrate',
                    'ghcr.io/cloudnative-pg/postgresql')

    def test_exact_repositories_and_lowercase_sha256_are_accepted(self):
        for repository in self.REPOSITORIES:
            with self.subTest(repository=repository):
                self.assertTrue(s1.digest_pinned_reference(repository + '@sha256:' + '0123456789abcdef' * 4,
                                                          repository))

    def test_digest_format_must_be_exact(self):
        suffixes = ('', ':latest', '@sha256:', '@sha256:' + 'a' * 63, '@sha256:' + 'a' * 65,
                    '@sha256:' + 'A' * 64, '@sha256:' + 'g' * 64, '@sha512:' + 'a' * 64,
                    '@sha256:' + 'a' * 64 + '\n', '@sha256:' + 'a' * 63 + ' ',
                    '@sha256:' + 'a' * 63 + '@', ':v1@sha256:' + 'a' * 64)
        for repository in self.REPOSITORIES:
            for suffix in suffixes:
                with self.subTest(repository=repository, suffix=suffix):
                    self.assertFalse(s1.digest_pinned_reference(repository + suffix, repository))

    def test_repository_must_match_exactly(self):
        repository = self.REPOSITORIES[0]
        for name in (self.REPOSITORIES[1], 'ghcr.io/another/workspec', repository + '/extra',
                     repository.upper(), ' ' + repository):
            with self.subTest(name=name):
                self.assertFalse(s1.digest_pinned_reference(name + '@sha256:' + 'a' * 64, repository))

    def test_reference_must_be_a_string(self):
        for value in (None, 123, {}, [], b'ghcr.io/fieldstatenz/workspec'):
            with self.subTest(value=value):
                self.assertFalse(s1.digest_pinned_reference(value, self.REPOSITORIES[0]))


class WorkSpecS1(unittest.TestCase):
    def setUp(self):
        self.contract, self.composition, self.steps = copy.deepcopy(s1.load())

    def refused(self, text):
        errors = s1.evaluate(self.contract, self.composition, self.steps)
        self.assertTrue(any(text in error for error in errors), errors)

    def runtime(self):
        return self.steps['migration'][1]

    def migration(self):
        return self.steps['migration'][0]

    def pod(self, doc):
        return doc['spec']['template']['spec']

    def test_repository_fixture_passes(self):
        self.assertEqual(s1.check(), [])

    def test_cli_exports_the_six_real_resource_shapes(self):
        result = subprocess.run([sys.executable, str(s1.ROOT / 'scripts/workspec_contract.py'), '--manifests'],
                                capture_output=True, text=True, check=True)
        docs = list(yaml.safe_load_all(result.stdout))
        self.assertEqual([doc['kind'] for doc in docs],
                         ['Cluster', 'PersistentVolumeClaim', 'PersistentVolumeClaim', 'Job', 'Job', 'Deployment'])

    def test_active_or_non_synthetic_composition_is_refused(self):
        for field in ('offline', 'synthetic'):
            with self.subTest(field=field):
                altered = copy.deepcopy(self.composition)
                altered[field] = False
                self.assertIn('workspec S1: fixture must stay offline', s1.evaluate(self.contract, altered, self.steps))

    def test_nonzero_or_implicit_replicas_are_refused(self):
        for value in (1, 2, -1, True, '0', None):
            with self.subTest(value=value):
                self.runtime()['spec']['replicas'] = value
                self.refused('zero replicas')

    def test_rolling_update_is_refused(self):
        self.runtime()['spec']['strategy'] = {'type': 'RollingUpdate'}
        self.refused('single writer requires Recreate')

    def test_runtime_cannot_bypass_ownership_entrypoint(self):
        self.pod(self.runtime())['containers'][0]['command'] = ['node', 'artifacts/api-server/dist/index.mjs']
        self.refused('image ownership entrypoint')

    def test_runtime_cannot_start_an_init_or_sidecar_writer(self):
        self.pod(self.runtime())['initContainers'] = [{'name': 'writer', 'image': 'bad'}]
        self.refused('no init/sidecar writers')

    def test_namespace_must_be_trial_client_namespace(self):
        self.composition['namespace'] = 'platform-system'
        self.refused('client-workspec-trial')

    def test_no_resource_can_escape_client_namespace(self):
        self.steps['checkpoint'][0]['metadata']['namespace'] = 'keycloak'
        self.refused('all resources must belong')

    def test_platform_namespace_labels_are_refused(self):
        self.runtime()['metadata']['labels'] = {'fieldstate.nz/layer': 'platform'}
        self.refused('unsupported resource metadata or labels')

    def test_namespace_application_route_and_generator_resources_are_refused(self):
        for kind in ('Namespace', 'Application', 'HTTPRoute', 'ExternalSecret', 'Secret'):
            with self.subTest(kind=kind):
                steps = copy.deepcopy(self.steps)
                steps['checkpoint'].append({'apiVersion': 'v1', 'kind': kind,
                                            'metadata': {'name': 'extra'}, 'spec': {}})
                self.assertTrue(s1.evaluate(self.contract, self.composition, steps))

    def test_shared_db_secret_and_literal_url_are_refused_for_every_consumer(self):
        for document in (self.steps['checkpoint'][3], self.migration(), self.runtime()):
            for value in ({'secretKeyRef': {'name': 'keycloak-db-app', 'key': 'uri'}},
                          {'secretKeyRef': {'name': 'workspecdb', 'key': 'uri'}}):
                with self.subTest(kind=document['kind'], reference=value):
                    saved = copy.deepcopy(document)
                    env = self.pod(document)['containers'][0]['env']
                    next(entry for entry in env if entry['name'] == 'DATABASE_URL')['valueFrom'] = value
                    self.assertTrue(s1.evaluate(self.contract, self.composition, self.steps))
                    document.clear()
                    document.update(saved)
        self.pod(self.runtime())['containers'][0]['env'].append({'name': 'DATABASE_URL', 'value': 'postgres://shared'})
        self.refused('app DB')

    def test_database_cannot_restore_from_shared_cluster(self):
        self.steps['checkpoint'][0]['spec']['bootstrap'] = {'recovery': {'source': 'keycloak-db'}}
        self.refused('app-owned PostgreSQL')

    def test_database_cannot_add_external_cluster(self):
        self.steps['checkpoint'][0]['spec']['externalClusters'] = [{'name': 'shared-db'}]
        self.refused('reference a shared database')

    def test_stores_are_retained_and_cannot_use_existing_claims(self):
        self.steps['checkpoint'][1]['metadata']['annotations'].pop('argocd.argoproj.io/sync-options')
        self.refused('retention')
        self.pod(self.runtime())['volumes'][0]['persistentVolumeClaim']['claimName'] = 'shared-git'
        self.refused('app-owned git store')

    def test_unpinned_and_wrong_repository_images_are_refused(self):
        for role in ('runtime', 'migration'):
            for value in ('ghcr.io/fieldstatenz/workspec:latest', 'ghcr.io/other/app@sha256:' + 'a' * 64,
                          'ghcr.io/fieldstatenz/workspec@sha256:short'):
                with self.subTest(role=role, reference=value):
                    composition = copy.deepcopy(self.composition)
                    composition['images'][role]['reference'] = value
                    self.assertTrue(s1.evaluate(self.contract, composition, self.steps))

    def test_mismatched_and_short_source_revisions_are_refused(self):
        self.composition['images']['migration']['revision'] = 'a' * 40
        self.refused('share source revision')
        self.composition['images']['runtime']['revision'] = 'abc123'
        self.refused('full source revision')

    def test_manifests_must_use_the_declared_pair(self):
        self.pod(self.migration())['containers'][0]['image'] = self.composition['images']['runtime']['reference']
        self.refused('maintenance image')
        self.pod(self.runtime())['containers'][0]['image'] = self.composition['images']['migration']['reference']
        self.refused('paired image')

    def test_postgres_is_digest_pinned(self):
        self.steps['checkpoint'][0]['spec']['imageName'] = 'postgres:16'
        self.refused('PostgreSQL image must be digest pinned')

    def test_checkpoint_only_step_cannot_contain_migration_or_advance_runtime(self):
        self.steps['checkpoint'].append(self.runtime())
        self.refused('resource set or apply ordering')

    def test_order_is_checkpoint_then_migration_then_runtime(self):
        for step, index in (('checkpoint', 3), ('migration', 0), ('migration', 1)):
            with self.subTest(step=step, index=index):
                steps = copy.deepcopy(self.steps)
                steps[step][index]['metadata']['annotations']['argocd.argoproj.io/sync-wave'] = '0'
                self.assertTrue(any('ordering' in e for e in s1.evaluate(self.contract, self.composition, steps)))

    def test_hooks_and_health_ignored_jobs_are_refused(self):
        self.migration()['metadata']['annotations']['argocd.argoproj.io/hook'] = 'PreSync'
        self.refused('plain Jobs required')

    def test_failed_job_cannot_restart_or_retry(self):
        self.migration()['spec']['backoffLimit'] = 1
        self.refused('fail closed')
        self.pod(self.migration())['restartPolicy'] = 'OnFailure'
        self.refused('never restart')

    def test_checkpoint_binding_required_and_cannot_claim_real_receipt(self):
        self.composition['checkpoint']['sha256sums'] = ''
        self.refused('SHA256SUMS hash required')
        self.composition['checkpoint']['receipt'] = 'observed'
        self.refused('cannot claim an observed receipt')

    def test_checkpoint_verification_cannot_be_removed_or_bypassed(self):
        self.pod(self.migration())['initContainers'] = []
        self.refused('requires the bound checkpoint')

    def test_checkpoint_verification_binds_id_hash_and_read_only_volume(self):
        for field, value in (('args', ['true']), ('env', []), ('volumeMounts', [])):
            with self.subTest(field=field):
                steps = copy.deepcopy(self.steps)
                self.pod(steps['migration'][0])['initContainers'][0][field] = value
                self.assertTrue(any('requires the bound checkpoint' in e
                                    for e in s1.evaluate(self.contract, self.composition, steps)))

    def test_maintenance_pod_revision_must_match_the_image_pair(self):
        self.migration()['spec']['template']['metadata']['labels']['org.opencontainers.image.revision'] = 'a' * 40
        self.refused('maintenance pod metadata')

    def test_runtime_pod_revision_and_version_must_match(self):
        self.runtime()['spec']['template']['metadata']['labels']['org.opencontainers.image.revision'] = 'a' * 40
        self.refused('paired source revision')

    def test_database_liveness_probe_is_refused(self):
        self.pod(self.runtime())['containers'][0]['livenessProbe'] = {'httpGet': {'path': '/api/healthz', 'port': 8080}}
        self.refused('safe probes')

    def test_fabric_connectors_or_datasources_are_not_workspec_s1(self):
        self.composition['dataSources'] = ['platform-db']
        self.composition['connectors'] = ['ndc-postgres']
        self.refused('unsupported composition keys')

    def test_secret_retention_refresh_and_recreation_are_pinned(self):
        for field, value in (('generatorRefreshInterval', '1h'), ('creationPolicy', 'Owner'),
                             ('retention', ''), ('recreate', True), ('source', 'staging')):
            with self.subTest(field=field):
                contract = copy.deepcopy(self.contract)
                contract['secrets'][field] = value
                self.assertTrue(any('generated secrets' in e for e in s1.evaluate(contract, self.composition, self.steps)))

    def test_unsupported_and_missing_structures_fail_closed(self):
        for value in ({}, None, [], 'invalid'):
            with self.subTest(value=value):
                self.assertTrue(s1.evaluate(self.contract, value, self.steps))


class OfflineBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'environments/lucentroot').mkdir(parents=True)
        (self.root / 'fixtures/workspec-trial').mkdir(parents=True)
        (self.root / 'contracts').mkdir()

    def write(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(value))

    def test_kustomize_resources_components_bases_and_patches_cannot_reach_fixture(self):
        for key in ('resources', 'components', 'bases', 'patchesStrategicMerge', 'transformers', 'generators'):
            with self.subTest(key=key):
                self.write('environments/lucentroot/kustomization.yaml',
                           {'kind': 'Kustomization', key: ['../../fixtures/workspec-trial/migration.yaml']})
                self.assertTrue(s1.offline_problems(self.root))

    def test_remote_and_capitalized_kustomization_edges_are_also_refused(self):
        (self.root / 'environments/lucentroot/Kustomization').write_text(yaml.safe_dump({
            'resources': ['https://github.com/FieldstateNZ/saas-fabric-platform//fixtures/workspec-trial?ref=main']}))
        self.assertTrue(s1.offline_problems(self.root))

    def test_generators_and_patches_cannot_embed_fixture(self):
        for value in ({'configMapGenerator': [{'name': 'bad', 'files': ['data=../../fixtures/workspec-trial/migration.yaml']}]},
                      {'patches': [{'path': '../../fixtures/workspec-trial/migration.yaml'}]},
                      {'replacements': [{'path': '../../fixtures/workspec-trial/migration.yaml'}]},
                      {'helmCharts': [{'valuesFile': '../../fixtures/workspec-trial/composition.yaml'}]}):
            with self.subTest(value=value):
                self.write('environments/lucentroot/kustomization.yaml', {'kind': 'Kustomization', **value})
                self.assertTrue(s1.offline_problems(self.root))

    def test_application_and_applicationset_sources_cannot_reach_fixture_or_contract(self):
        for kind in ('Application', 'ApplicationSet'):
            for field in ('source', 'sources'):
                with self.subTest(kind=kind, field=field):
                    source = {'path': 'applications/../fixtures/workspec-trial'}
                    spec = {field: source if field == 'source' else [source]}
                    if kind == 'ApplicationSet':
                        spec = {'template': {'spec': spec}}
                    self.write('app.yaml', {'kind': kind, 'spec': spec})
                    self.assertTrue(s1.offline_problems(self.root))
        self.write('app.yaml', {'kind': 'Application', 'spec': {'source': {'path': 'contracts'}}})
        self.assertTrue(s1.offline_problems(self.root))

    def test_positive_real_render_contains_no_trial_resources(self):
        render = self.root / '.render'
        self.write('.render/lucentroot/platform.yaml', {'kind': 'Deployment', 'metadata': {'name': 'saas-fabric'}})
        self.assertEqual(s1.offline_problems(self.root, render), [])
        self.write('.render/production/workspec.yaml', self.trial())
        self.assertTrue(s1.offline_problems(self.root, render))

    @staticmethod
    def trial():
        return {'kind': 'Deployment', 'metadata': {'name': 'workspec-enterprise', 'namespace': 'client-workspec-trial'}}

    def test_trial_edge_is_rejected_by_s1_repository_check(self):
        shutil.copytree(s1.ROOT / 'contracts', self.root / 'contracts', dirs_exist_ok=True)
        shutil.copytree(s1.ROOT / 'fixtures/workspec-trial', self.root / 'fixtures/workspec-trial', dirs_exist_ok=True)
        self.write('environments/lucentroot/kustomization.yaml',
                   {'kind': 'Kustomization', 'resources': ['../../fixtures/workspec-trial/migration.yaml']})
        errors = s1.check(self.root)
        self.assertTrue(any('reaches inert' in e for e in errors), errors)


if __name__ == '__main__':
    unittest.main()

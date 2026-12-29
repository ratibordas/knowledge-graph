"""A real CLI per call and disposable owner approvals, with no personal settings."""
from contextlib import closing
import json
import sqlite3

from kg.core import Graph
from test_cli import Sandbox


class Workspace(Sandbox):
    def setUp(self):
        super().setUp()
        self.api, self.ui, self.other = (self.root / n for n in ('api', 'ui', 'other'))
        for path in (self.root, self.api, self.ui, self.other):
            (path / '.git').mkdir(parents=True)
        self.prior = self.call('register', '--codex', cwd=self.api)

    def enroll(self):
        return self.call('workspace', '--codex', 'api', 'ui')

    def publish(self, cwd, **values):
        proposal = dict(key='signup', title='Signup', task='AI-123', rule='Retry later',
                        rationale='Temporary outage', scope='New users', exceptions='Invites') | values
        self.call('propose', cwd=cwd, data=proposal, agent=True)
        pid = self.call('status', cwd=cwd)['project_id']
        with closing(Graph(self.home / 'projects' / pid, cwd)) as db:
            key = proposal['key']
            db.approve(key, db.review(key)['token'])

    def test_legacy_registry_and_contending_registration_preserve_earlier_data(self):
        self.publish(self.api)
        with closing(sqlite3.connect(self.home / 'registry.sqlite')) as db:
            db.execute('DROP TABLE workspace_members')
            self.assertEqual(self.call('search', 'AI-123', agent=True, cwd=self.api)[0]['key'], 'signup')
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_schema WHERE name='workspace_members'").fetchall())
            db.execute('BEGIN IMMEDIATE')
            error = self.call('workspace', '--codex', 'api', 'ui', fail=True)
            self.assertIn('locked', error['error'])
            db.rollback()
            self.call('status', fail=True)
            hub = self.enroll()
            db.execute('BEGIN IMMEDIATE')
            self.call('workspace', '--clear', fail=True)
            db.rollback()
            self.assertEqual(self.call('status')['workspace']['id'], hub['project_id'])
        self.assertEqual(self.call('search', 'AI-123', agent=True)[0]['revision'], 1)

    def test_status_and_cross_repo_turn_keep_draft_and_writes_local(self):
        self.enroll()
        self.publish(self.api)
        event = dict(cwd=str(self.root), session_id='synthetic-session', turn_id='7',
                     hook_event_name='UserPromptSubmit', prompt='remember this decision')
        self.call('hook', data=event, agent=True)
        pending = self.call('propose', cwd=self.ui, agent=True,
                            data=dict(key='login', title='Signup', rule='Check eligibility'))
        self.assertEqual(pending['repo'], 'ui')
        self.call('hook', data=event | {'hook_event_name': 'Stop'}, agent=True)
        status = self.call('status', agent=True)
        self.assertEqual(status['events']['missed'], [])
        self.assertEqual(status['pending_keys'], [])
        stats = status['workspace']['summaries']
        self.assertEqual(stats['api']['approved'], 1)
        self.assertEqual(stats['ui']['pending'], 1)
        self.assertNotIn('login', json.dumps(stats))
        self.assertEqual(self.call('history','login','--repo','ui',agent=True),
                         [{'repo': 'ui', 'revision': 1}])
        self.assertEqual(self.call('history','login',agent=True), [])

    def test_disabled_or_missing_root_cannot_continue_sharing(self):
        self.enroll()
        self.publish(self.api)
        self.ui.rename(self.root / 'missing')
        self.call('register', '--private')
        self.call('search', 'AI-123', agent=True, fail=True)
        self.assertNotIn('workspace', self.call('status', cwd=self.api, agent=True))
        self.assertEqual(self.call('search', 'AI-123', cwd=self.api, agent=True)[0]['key'], 'signup')

    def test_external_member_and_worktree_use_repository_identity_and_local_source(self):
        external = self.base / 'frontend'
        checkout = self.base / 'second'
        for directory in (external, checkout):
            (directory / '.git').mkdir(parents=True)
        self.call('workspace', '--codex', 'api', external)
        self.call('register', '--worktree', self.prior['project_id'], cwd=checkout)
        for directory, text in ((self.api, 'original'), (checkout, 'changed')):
            (directory / 'policy.md').write_text(text)
        self.publish(self.api, source='policy.md')
        local, = self.call('search', 'AI-123', agent=True, cwd=checkout)
        self.assertEqual((local['repo'], local['status']), ('api', 'stale'))
        shared, = self.call('search', 'AI-123', agent=True, cwd=external)
        self.assertEqual((shared['repo'], shared['status']), ('api', 'verified'))
        self.call('workspace', '--codex', 'api', checkout, fail=True)
        self.assertEqual(self.call('status', cwd=external)['repo'], 'frontend')

    def test_owner_selects_roots_without_merging_or_opening_siblings(self):
        self.publish(self.api)
        self.call('workspace', '--codex', 'api', 'ui', agent=True, fail=True)
        self.call('workspace', '--codex', 'api', 'missing', fail=True)
        self.call('status', fail=True)
        hub = self.enroll()
        self.assertEqual(hub, self.enroll())
        self.assertEqual(hub['workspace']['repositories'], ['work', 'api', 'ui'])
        for path in (self.api, self.ui, self.root):
            status = self.call('status', cwd=path, agent=True)
            self.assertEqual(status['workspace']['id'], hub['project_id'])
            self.assertEqual(status['repo'], path.name)
            card, = self.call('search', 'AI-123', cwd=path, agent=True)
            self.assertEqual((card['repo'], card['revision']), ('api', 1))
        self.assertEqual(self.prior['project_id'], self.call('status', cwd=self.api)['project_id'])
        self.call('search', 'AI-123', cwd=self.other, agent=True, fail=True)
        self.call('propose', data=dict(title='X',rule='Test',source='api/secret.md'), agent=True, fail=True)
        self.call('register', '--private', cwd=self.api)
        self.assertEqual(self.call('search', 'AI-123', cwd=self.ui, agent=True), [])
        self.call('status', cwd=self.api, agent=True, fail=True)

    def test_same_keys_keep_independent_sources_methods_tests_and_history(self):
        self.enroll()
        self.publish(self.root, key='policy', rule='Offer retry')
        for repo, path in enumerate((self.api, self.ui)):
            (path / 'logic.py').write_text(f'def action(): return {repo}\n')
            (path / 'test_logic.py').write_text(f'def test_check(): assert {repo} == 0\n')
            self.publish(path, source='logic.py', method='action',
                         solution=path.name, test='test_logic.py::test_check')
            self.call('run', 'signup', 'test_logic.py::test_check', cwd=path, agent=True)
        cards = self.call('search', 'AI-123', agent=True)
        by_repo = {c['repo']: c for c in cards}
        self.assertEqual(set(by_repo), {'work', 'api', 'ui'})
        for repo, outcome in (('api','passed'), ('ui','failed')):
            row = by_repo[repo]
            self.assertEqual(row['latest_run']['outcome'], outcome)
            self.assertEqual(row['source_version'], row['symbol_observation']['sha256'])
            self.assertEqual(row['solution'], repo)
            self.assertEqual(self.call('search', 'signup', '--repo', repo, agent=True)[0]['repo'], repo)
            self.assertEqual(self.call('history', 'signup', '--repo', repo)[0]['runs'][0]['outcome'], outcome)
        (self.api / 'logic.py').write_text('def action(): return 42\n')
        rows = self.call('search', 'AI-123', cwd=self.ui, agent=True)
        self.assertEqual({c['repo']:c['status'] for c in rows},
                         {'api':'stale','ui':'verified','work':'verified'})
        self.assertNotIn('rule', next(c for c in rows if c['repo']=='api'))
        self.assertEqual(len(self.call('search', 'AI-123', '--local', cwd=self.ui, agent=True)), 1)

    def test_shared_tasks_and_features_link_unrelated_names_in_search_and_hooks(self):
        self.enroll()
        self.publish(self.root, key='policy', feature='access-policy', rule='Explain the refusal')
        self.publish(self.api, key='domain', method='validate_domain', test='checks/email_test.py::test_retry')
        self.publish(self.ui, key='screen', task='UI-890', feature='access-policy',
                     method='render_hint', solution='Preserve form data')
        for term in ['validate_domain', 'checks/email_test.py::test_retry', 'render_hint', 'access-policy']:
            result = self.call('search', term, cwd=self.ui, agent=True)
            self.assertEqual({c['repo'] for c in result}, {'api', 'work', 'ui'}, term)
        self.assertEqual([c['repo'] for c in self.call('search', 'validate_domain', '--text')], ['api'])
        self.assertEqual(self.call('search', 'validate_domain', '--repo', 'ui'), [])
        self.call('search', 'validate_domain', '--repo', '../other', fail=True, agent=True)
        event = dict(cwd=str(self.ui), session_id='s', turn_id='1',
                     hook_event_name='UserPromptSubmit', prompt='validate_domain')
        hook = self.call('hook', cwd=self.ui, agent=True, data=event)
        text = hook['hookSpecificOutput']['additionalContext']
        self.assertLessEqual(len(text), 3000)
        for name in ['api', 'work', 'ui']:
            self.assertRegex(text, f'"repo": *"{name}"')
        self.assertIn('validate_domain', text)
        self.assertNotIn(str(self.root), text)

    def test_workspace_conflict_hides_opposite_decision_even_when_not_a_search_hit(self):
        self.enroll()
        self.publish(self.api, condition='retry', result='allow', method='grant_access')
        self.publish(self.ui, condition='Retry', result='deny', task='different')
        rows = self.call('search', 'grant_access', agent=True)
        self.assertTrue(rows)
        self.assertTrue(all(r['status']=='conflicted' and 'rule' not in r for r in rows))
        self.assertEqual(rows, self.call('search', 'grant_access', '--repo', 'api', agent=True))
        self.assertEqual(rows, self.call('search', 'grant_access', '--local', cwd=self.api, agent=True))
        self.call('register', '--private', cwd=self.ui)
        row, = self.call('search', 'grant_access', agent=True)
        self.assertEqual(row['status'], 'verified')

    def test_historical_lookup_follows_the_applicable_business_revision_from_a_service(self):
        self.enroll()
        self.publish(self.root, rule='Block signup', feature='domain-check', valid_from='2025-01-01')
        self.publish(self.root, rule='Allow signup', feature='domain-check', valid_from='2025-07-01',
                     expected_revision=1)
        self.publish(self.api, task='API-99', feature='domain-check', method='check_domain')
        for day, revision in [('2025-06-30', 1), ('2025-07-01', 2)]:
            rows = self.call('search', 'check_domain', '--at', day, cwd=self.ui, agent=True)
            self.assertEqual([(row['repo'], row['revision']) for row in rows],
                             [('api', 1), ('work', revision)])
        self.assertEqual([card['revision'] for card in
                          self.call('history', 'signup', '--repo', 'work', cwd=self.api)], [2, 1])

    def test_lookup_leaves_empty_members_untouched_and_rejects_missing_ledger(self):
        hub = self.enroll()
        self.publish(self.api)
        directories = self.home / 'projects'
        self.assertEqual(len(list(directories.glob('*/graph.sqlite'))), 1)
        self.assertEqual(len(self.call('search', 'AI-123', agent=True)), 1)
        self.assertEqual(len(list(directories.glob('*/graph.sqlite'))), 1)
        (directories / self.prior['project_id'] / 'exclusions.sqlite').unlink()
        self.call('search', 'AI-123', agent=True, fail=True)
        self.assertFalse((directories / hub['project_id'] / 'graph.sqlite').exists())
        status = self.call('status', agent=True)
        self.assertTrue(status['workspace']['summaries']['api']['unavailable'])

    def test_membership_removal_replacement_and_clear_do_not_delete_local_history(self):
        self.enroll()
        self.publish(self.api)
        self.publish(self.ui, key='hidden', task='B-700')
        self.call('workspace', '--codex', 'api')
        self.assertEqual(self.call('search', 'B-700', cwd=self.api, agent=True), [])
        self.assertEqual(self.call('search', 'AI-123', cwd=self.ui, agent=True), [])
        self.assertEqual(self.call('search', 'B-700', cwd=self.ui, agent=True)[0]['key'], 'hidden')
        self.enroll()
        self.ui.rename(self.root / 'archived')
        (self.ui / '.git').mkdir(parents=True)
        self.call('status', cwd=self.ui, fail=True, agent=True)
        self.assertEqual(self.call('search', 'B-700', cwd=self.api, agent=True), [])
        self.call('workspace', '--codex', 'ui', fail=True)
        self.assertEqual(self.call('search', 'AI-123', agent=True)[0]['repo'], 'api')
        self.call('workspace', '--clear')
        self.assertNotIn('workspace', self.call('status', cwd=self.api))
        self.assertEqual(self.call('search', 'AI-123', agent=True), [])
        self.assertEqual(self.call('search', 'AI-123', cwd=self.api)[0]['key'], 'signup')

    def test_preexisting_personal_project_and_unrelated_drafts_stay_private(self):
        personal = self.base / 'personal'
        (personal / '.git').mkdir(parents=True)
        self.call('register','--codex',cwd=personal)
        self.publish(personal, key='outside', rule='Personal only')
        self.enroll()
        self.publish(self.api, key='shared')
        self.call('propose', cwd=self.ui, agent=True, data=dict(key='draft', title='test',
                  rule='pending', task='AI-123'))
        self.assertEqual([c['key'] for c in self.call('search','AI-123',agent=True)], ['shared'])
        self.assertEqual([c['key'] for c in self.call('search','AI-123',cwd=personal,agent=True)], ['outside'])
        self.call('workspace','--codex', self.ui, cwd=personal, fail=True)
        self.assertNotIn('workspace',self.call('status',cwd=personal))
        self.assertIn('workspace',self.call('status',cwd=self.ui))

    def test_doctor_checks_common_verified_results_without_copying_data(self):
        self.call('doctor', '--workspace', cwd=self.api, agent=True, fail=True)
        hub = self.enroll()
        self.publish(self.api)
        self.call('doctor', '--query', 'AI-123', fail=True)
        for root in (self.root, self.api, self.ui):
            report = self.call('doctor', '--workspace', '--query', 'AI-123', cwd=root, agent=True)
            self.assertTrue(report['ok'])
            self.assertEqual(report['workspace_id'], hub['project_id'])
            self.assertEqual(report['repo'], root.name)
            self.assertEqual(report['repositories']['ui']['storage'], 'empty')
            self.assertEqual(report['common_matches'], [{'key':'signup', 'repo':'api', 'revision':1}])
            self.assertNotIn('Retry later', json.dumps(report))
        self.assertEqual(len(list((self.home / 'projects').glob('*/graph.sqlite'))), 1)
        self.assertEqual(len(list((self.home / 'projects').glob('*/events.sqlite'))), 1)
        report = self.call('doctor', '--workspace', '--query', 'missing-thing', agent=True, fail=True)
        self.assertFalse(report['common_matches'])
        self.call('register', '--private', cwd=self.api)
        report = self.call('doctor', '--workspace', agent=True)
        self.assertNotIn('api', report['repositories'])
        self.ui.rename(self.root / 'moved')
        report = self.call('doctor', '--workspace', agent=True, fail=True)
        self.assertEqual(report['unavailable'], 1)

    def test_doctor_fails_closed_when_a_graph_or_ledger_is_missing(self):
        self.enroll()
        self.publish(self.api)
        self.publish(self.ui)
        for path, name in ((self.api, 'graph.sqlite'), (self.ui, 'exclusions.sqlite')):
            key = self.call('status', cwd=path)['project_id']
            (self.home / 'projects' / key / name).unlink()
        report = self.call('doctor', '--workspace', '--query', 'AI-123', agent=True, fail=True)
        for name in ('api','ui'):
            self.assertEqual(report['repositories'][name]['storage'], 'unavailable')
        self.assertNotIn('common_matches', report)

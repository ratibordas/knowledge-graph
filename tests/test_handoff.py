"""Replay the two-chat workflow without any model calls or personal projects."""
from contextlib import closing
import json
from pathlib import Path
import shutil

from kg.core import Graph
from test_cli import Sandbox


class Handoff(Sandbox):
    def test_api_contract_reaches_a_fresh_web_session_and_evidence_stays_local(self):
        fixture = Path(__file__).parent / 'fixtures/handoff'
        shutil.copytree(fixture, self.root, dirs_exist_ok=True)
        api, web = self.root / 'api', self.root / 'web'
        for service in (api, web):
            (service / '.git').mkdir()
        self.call('workspace', '--codex', 'api', 'web')
        contract = dict(key='weather-delay', task='SHIP-42', title='Weather delays', source='owner',
                        scope='Shipment tracking', exceptions='Keep other states unchanged',
                        rule='Display Weather pause and disable refresh for amber_hold',
                        rationale='Reduce load on the carrier', method='shipment_state',
                        test='test_contract.py::test_delay')
        self.call('propose', data=contract, cwd=api, agent=True)
        run = self.call('run', contract['key'], contract['test'], cwd=api, agent=True)
        self.assertEqual(run['outcome'], 'passed')
        self.assertEqual(self.call('search', 'SHIP-42', cwd=web, agent=True), [])
        project_id = self.call('status', cwd=api)['project_id']
        with closing(Graph(self.home / 'projects' / project_id, api)) as graph:
            graph.approve(contract['key'], graph.review(contract['key'])['token'])

        event = dict(cwd=str(web), hook_event_name='UserPromptSubmit', session_id='second-chat',
                     turn_id='first', prompt='Fix tracking for SHIP-42')
        hook = self.call('hook', cwd=web, data=event, agent=True)
        context = hook['hookSpecificOutput']['additionalContext']
        self.assertIn(contract['rule'], context)
        self.assertIn('"repo":"api"', context)
        self.assertEqual(self.call('search', 'SHIP-42', '--local', cwd=web, agent=True), [])
        target = 'test_presentation.py::test_tracking'
        before = self.call('run', 'tracking', target, cwd=web, agent=True)
        self.assertEqual(before['outcome'], 'failed')
        view = web / 'presentation.py'
        # Deterministic stand-in for the edit performed by the second chat.
        view.write_text(view.read_text().replace('    if state == "cancelled":',
            '    if state == "amber_hold":\n        return "Weather pause", False\n    if state == "cancelled":'))
        patch = dict(contract, key='tracking', method='tracking_message', test=target,
                     source='presentation.py', run_id=before['run_id'])
        proposal = self.call('propose', data=patch, cwd=web, agent=True)
        self.assertEqual((proposal['repo'], proposal['status']), ('web', 'proposed'))
        after = self.call('run', 'tracking', target, cwd=web, agent=True)
        self.assertEqual(after['outcome'], 'passed')
        history, = self.call('history', 'tracking', '--repo', 'web', cwd=api)
        self.assertEqual([r['outcome'] for r in history['runs']], ['passed', 'failed'])
        self.assertNotIn(run['run_id'], json.dumps(history))
        api_card, = self.call('search', 'SHIP-42', agent=True)
        self.assertEqual(api_card['latest_run']['run_id'], run['run_id'])

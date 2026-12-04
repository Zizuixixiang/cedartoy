#!/usr/bin/env python3
"""Generate a standalone offline /fwti page for screenshots. Select a pair with ?case=VOID-SFL."""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests_toy import test_personality_integration as integration
from tests_toy.test_fwti_pair import CASES, compare_profiles


def build_page():
    cases = {}
    for a, b, _ in CASES:
        server = integration.PersonalityIntegrationTests()
        try:
            server.setUp()
            status, page = server.request('/fwti')
            assert status == 200
            pair, _ = compare_profiles(server, a, b)
            cases[f'{a}-{b}'] = {
                'result': server.web('fwti', 'result', {}),
                'compare': pair,
                'code': server.mcp('fwti', 'share', {})['pair_code'],
            }
        finally:
            server.doCleanups()

    # Keep the real page, styles, restore path, compare button and return action.
    # Replay only the two reads from the disposable handler fixture.
    replay = """
    const records = JSON.parse(document.getElementById('fwti-fixture').textContent);
    const record = records[new URLSearchParams(location.search).get('case') || 'VOID-VOID'];
    window.fetch = async (url, init) => {
      const body = JSON.parse(init.body);
      if (url === '/api/fwti/result') return {ok: true, json: async () => record.result};
      if (url === '/api/fwti/compare' && body.player_id_b === record.code &&
          body.session_id === record.result.session_id) {
        return {ok: true, json: async () => record.compare};
      }
      throw new Error('离线样例没有这次请求 ' + url);
    };
    resume().then(() => {
      $('comparePlayerId').value = record.code;
      $('compareButton').click();
    });"""
    page = re.sub(r'^ *<link [^>]*https://fonts\.[^>]*>\n', '', page, flags=re.M)
    payload = json.dumps(cases, ensure_ascii=False).replace('<', r'\u003c')
    assert page.count('    resume();') == 1
    records = f'<script type="application/json" id="fwti-fixture">{payload}</script>'
    return page.replace('<script>', records + '\n  <script>', 1).replace('    resume();', replay)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.write_text(build_page(), encoding='utf-8')

#!/usr/bin/env python3
"""Build an offline /lbti with real handler responses from synthetic, shared answer sheets."""
import argparse
import json
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from open_personality_tests import lbti
from tests_toy import test_personality_integration as integration
from tests_toy.test_open_personality_tests import lbti_answers


def answers(totals):
    return [v for n in totals for v in (n // 2, n - n // 2)]


def capture(left, right, history=None):
    fixture = integration.PersonalityIntegrationTests()
    try:
        fixture.setUp()
        status, page = fixture.request('/lbti')
        assert status == 200
        for call, values in ((fixture.web, left), (fixture.mcp, right)):
            run = call('lbti', 'start', {'mode': 'full_fast'})
            call('lbti', 'answer_batch', {**fixture.meta(run), 'answers': values})
        own = fixture.web('lbti', 'result', {})
        own_code = fixture.web('lbti', 'share', {})['pair_code']
        peer = fixture.mcp('lbti', 'share', {})['pair_code']
        if history:
            # Remove observations only from the disposable database, after scoring and consent.
            with sqlite3.connect(integration.server.SESSIONS_DB_PATH) as db:
                db.execute("""UPDATE test_results SET result_detail=json_remove(
                           result_detail, '$.scores', '$.levels.A1') WHERE game='lbti' AND player_id='2:2'""")
                if history == 'prototype':
                    db.execute("""UPDATE test_results SET result_detail=json_remove(
                               result_detail, '$.scores', '$.levels') WHERE game='lbti'""")
        web = fixture.web('lbti', 'compare', {'player_id_b': peer})
        mcp = fixture.mcp('lbti', 'compare', {'player_id_b': own_code})
        for row in web['result_data']['analysis']['dimensions']:
            a, b = (v if v is not None else '缺失' for v in (row['a'], row['b']))
            assert f"{row['name']} {a}/{b}" in web['result']
            assert f"{row['name']} {b}/{a}" in mcp['result']
        return page, dict(own=own, peer=peer, web=web), mcp['result']
    finally:
        fixture.doCleanups()


def build_page():
    moon, dazi = (lbti_answers(lbti.TYPES[code]['pattern']) for code in ('WHITEMOON', 'DAZI'))
    middle = answers([5] * 10)
    risk = answers([8, 8, 5, 5, 5, 8, 8, 5, 5, 5])
    cases = [
        ('moon-dazi', moon, dazi, None), ('dazi-moon', dazi, moon, None),
        ('same-type', moon, answers([4, 8, 4, 4, 6, 4, 6, 4, 4, 4]), None),
        ('middle', middle, middle, None), ('risk', risk, risk, None),
        ('range', answers([2, 3, 4, 5, 6, 7, 8, 2, 5, 8]), answers([8, 7, 6, 5, 4, 3, 2, 8, 5, 2]), None),
        ('history', moon, dazi, 'levels'), ('prototype', moon, dazi, 'prototype'),
    ]
    records, mcp = {}, {}
    for key, a, b, history in cases:
        page, records[key], mcp[key] = capture(a, b, history)
    # Identical perspective, separate real submissions on the Web and MCP transports.
    assert records['moon-dazi']['web']['result'] == mcp['dazi-moon']
    assert records['dazi-moon']['web']['result'] == mcp['moon-dazi']
    for key in ('middle', 'risk'):
        assert records[key]['web']['result'] == mcp[key]

    replay = """
    const records = JSON.parse(document.getElementById('lbti-fixture').textContent);
    const record = records[new URLSearchParams(location.search).get('case') || 'moon-dazi'];
    window.fetch = async (url, init) => {
      const body = JSON.parse(init.body);
      if (url === '/api/lbti/result') return {ok: true, json: async () => record.own};
      if (url === '/api/lbti/compare' && body.session_id === record.own.session_id &&
          body.player_id_b === record.peer) return {ok: true, json: async () => record.web};
      throw new Error('离线样例没有这次请求 ' + url);
    };
    resume().then(() => {
      $('comparePlayerId').value = record.peer;
      $('compareButton').click();
    });"""
    page = re.sub(r'^ *<link [^>]*https://fonts\.[^>]*>\n', '', page, flags=re.M)
    payload = json.dumps(records, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')
    assert page.count('    resume();') == 1
    records_tag = f'<script type="application/json" id="lbti-fixture">{payload}</script>'
    return page.replace('<script>', records_tag + '\n  <script>', 1).replace('    resume();', replay)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.write_text(build_page(), encoding='utf-8')

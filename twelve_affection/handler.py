"""独立引擎入口；导入时仅构建工具描述，路由由主助手接入。"""

import os

from open_personality_tests.common import ProfileEngine

from . import questions, scoring

GAME = "twelve_affection"
DB_PATH = os.getenv("SESSIONS_DB", "/opt/cedartoy/data/sessions.db")
ACCOUNT_DB_PATH = os.getenv("TURTLE_SOUP_DB", "/opt/cedartoy/turtle-soup/backend/turtle_soup.db")

_engine = ProfileEngine(
    game=GAME, title="十二系情感人格测试", db_path=lambda: DB_PATH,
    account_db_path=lambda: ACCOUNT_DB_PATH, questions=questions, scoring=scoring,
    answer_min=1, answer_max=5, prompt=questions.PROMPT,
)
TOOLS = _engine.tools
handle_mcp = _engine.handle_mcp
twelve_affection_start = _engine.start
twelve_affection_answer = _engine.answer
twelve_affection_answer_batch = _engine.answer_batch
twelve_affection_get_result = _engine.get_result
twelve_affection_compare = _engine.compare
twelve_affection_compare_data = _engine.compare_data

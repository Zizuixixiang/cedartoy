"""Opt-in, offline assessment package. Importing never registers games or opens a DB."""
from importlib import import_module

from scale_test_engine import ScaleTestEngine
from .common import ProfileEngine, Questions, Scoring, validate


GAMES = ('lbti', 'fwti', 'kuma', 'ipip_big_five')


def _module(game):
    if game not in GAMES:
        raise ValueError(f'未知测评 {game!r}')
    return import_module(f'.{game}', __name__)


def get_intro(game):
    module = _module(game)
    return {'game': game, 'title': module.TITLE, 'instruction': module.PROMPT, **module.SOURCE}


def get_questions(game, meta_answer=None):
    """Public prompts and original option values for renderers; FWTI starts at META."""
    module = _module(game)
    questions = module.question_path(meta_answer) if game == 'fwti' else module.ITEMS
    return [dict(id=q['id'], **ScaleTestEngine._public_question(q)) for q in questions]


def score_answers(game, answers, *, retreat_count=0):
    """Score a complete ordered path and return JSON-serializable result detail."""
    module = _module(game)
    if not isinstance(answers, (list, tuple)) or not answers:
        raise ValueError('需要完整的答案数组。')
    if type(retreat_count) is not int or retreat_count < 0 or (game != 'fwti' and retreat_count):
        raise ValueError('仅 FWTI 支持非负整数改答次数。')
    if game == 'fwti':
        questions = module.question_path(answers[0])
        validate(questions, answers)
        return module.score(questions, answers, retreat_count)
    return Scoring(module).score_answers(module.ITEMS, answers)


def format_result(game, result):
    return _module(game).report(result)


def build_engine(game, db_path, account_db_path=None):
    """Accept explicit database paths or the shared engine's path callbacks."""
    module = _module(game)
    engine_class = ScaleTestEngine
    if game == 'fwti':
        from .fwti_engine import FwtiEngine
        engine_class = FwtiEngine
    elif game == 'ipip_big_five':
        engine_class = ProfileEngine
    questions = Questions(module.ITEMS, 32 if game == 'fwti' else None)
    values = [o['value'] for q in module.ITEMS for o in q['options']]
    db = db_path if callable(db_path) else lambda: db_path
    accounts = account_db_path
    if accounts is not None and not callable(accounts):
        accounts = lambda: account_db_path
    return engine_class(game=game, title=module.TITLE, db_path=db, account_db_path=accounts,
                        questions=questions, scoring=Scoring(module), answer_min=min(values),
                        answer_max=4 if game == 'fwti' else max(values), prompt=module.PROMPT,
                        supports_compare=game != 'ipip_big_five')

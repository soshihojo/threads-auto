"""Synthetic regressions: no invented consent, clipped questions, or stale consultation counts."""
from datetime import datetime, timedelta
import pytest
from src import line_bot as b


def message(role, text, at):
    return dict(role=role, text=text, created_at=at)


def resumed_history(gap_days=40):
    old = datetime(2020, 1, 1, 10)
    current = old + timedelta(days=gap_days)
    history = [message('assistant', '以前の相談だけで話した内容', old.isoformat()) for _ in range(7)]
    history += [message('user', '鑑定番号4826', current.isoformat()),
                message('assistant', b.WEB_DIAG_INTRO + '今回の診断内容。' * 40,
                        (current + timedelta(seconds=20)).isoformat()),
                message('user', '最後は挨拶を送りました',
                        (current + timedelta(minutes=1)).isoformat())]
    return history


@pytest.mark.parametrize('incoming', ['自分の勘だと判断できません。お願いします',
                                     '料金を知りたいです', '少し考えたいです'])
def test_offer_always_carries_the_real_menu(monkeypatch, incoming):
    """★2026-09-10：生成が何を返しても、商品の中身（価格・リンク）は必ず載る。

    9/9のPRは、この保証を「生成そのものを禁じる」ことで取ろうとして、
    オファーの冒頭・専用目次・潮見を薦める理由を丸ごと外した。実害として、
    みか♪さんに流産の話の直後、椿の声でもない定型の同意確認が出た。
    生成は戻す。守るべき線は【メニューが必ず付くこと】の方や。
    """
    monkeypatch.setattr(b, 'complete', lambda *a, **k: 'モデルの出力')
    text = b.generate_offer({}, [message('user', '前の相談の話', '2020-01-01')], incoming)
    assert b.OFFER_MENU in text
    assert b.URL_KANTEI in text and b.URL_SHIOMI in text
    assert '3,980円' in text and '9,800円' in text


def test_offer_falls_back_to_fixed_intro_when_the_model_dies(monkeypatch):
    """生成が落ちても、オファー自体は送る（冒頭だけ固定文に落ちる）。"""
    def boom(*a, **k):
        raise RuntimeError('model down')
    monkeypatch.setattr(b, 'complete', boom)
    text = b.generate_offer({}, [message('user', '前の相談の話', '2020-01-01')], 'お願いします')
    assert text == b.OFFER_INTRO_FALLBACK + '\n\n' + b.OFFER_MENU


@pytest.mark.parametrize('days,expected', [(29, 10), (30, 3), (40, 3)])
def test_restart_requires_long_gap_and_delivered_diagnosis(days, expected):
    history = resumed_history(days)
    original = list(history)
    assert len(b._current_consultation(history)) == expected
    assert history == original


@pytest.mark.parametrize('change', ['no_code', 'not_delivered', 'unknown_date', 'invalid_date'])
def test_partial_or_unverifiable_restart_keeps_count(change):
    history = resumed_history()
    if change == 'no_code': history[7]['text'] = '相談に戻りました'
    if change == 'not_delivered': history[8]['text'] = b.CODE_NOT_FOUND
    if change == 'unknown_date': history[6].pop('created_at')
    if change == 'invalid_date': history[7]['created_at'] = 'invalid'
    assert b._current_consultation(history) == history


def test_resending_code_same_day_does_not_reset_again():
    history = resumed_history()
    history += [message('user', '鑑定番号5678', '2020-02-10T11:00:00'),
                message('assistant', b.WEB_DIAG_INTRO + '診断', '2020-02-10T11:00:20')]
    current = b._current_consultation(history)
    assert len(current) == 5 and current[0]['text'] == '鑑定番号4826'


def test_old_offer_still_prevents_duplicate_offer(monkeypatch):
    history = resumed_history()
    history[0]['text'] = b.OFFER_MENU
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: history)
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: {'bot': 'on', 'note': ''})
    assert len(b._current_consultation(history)) == 3
    assert b._offer_already_sent('synthetic') is True


def test_permission_question_uses_the_persons_own_details(monkeypatch):
    """★2026-09-10：二択は、その人の話の具体を頭に置いた一通に戻す。

    実測325件で、定型の二択の直後に値段を聞いた6人は購入0人。
    具体の見立ての直後に聞いた17人は7人が購入（41%）。同じ「いくら？」でも、
    中身に反応して聞いた人は買い、選択を迫られて聞いた人は値踏みして去る。
    """
    monkeypatch.setattr(b, 'complete',
                        lambda *a, **k: '3日前の「もう何もない」いう一言な。'
                                        'このまま自分の勘で動くか、ウチが視てから動くか。')
    result = b.generate_ask_deeper({}, [], '状況の補足')
    assert '3日前' in result and b.ASK_DEEPER_MARK in result


@pytest.mark.parametrize('bad', ['そこは3,980円やで。勘で動くか、視てから動くか',
                                 'https://example.com を見て。勘で動くか、視てから動くか',
                                 'マーカーの無い、ただの返事'])
def test_permission_question_falls_back_when_the_generation_is_unusable(monkeypatch, bad):
    """値段・リンクが混じった時と、マーカーが無い時は定型文に戻す。

    マーカーが欠けると「もう聞いたか」の判定が壊れて、無言holdが復活する。
    """
    monkeypatch.setattr(b, 'complete', lambda *a, **k: bad)
    assert b.generate_ask_deeper({}, [], '状況の補足') == b.ASK_DEEPER


def test_old_turns_do_not_force_immediate_offer_or_question(monkeypatch):
    history = resumed_history()
    state = {'bot': 'on', 'note': ''}
    sent, contexts = [], []
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: sent.append(text) or True)
    monkeypatch.setattr(b, '_route_offer', lambda *a: pytest.fail('old replies cannot trigger offer'))
    monkeypatch.setattr(b, 'generate_ask_deeper', lambda *a: pytest.fail('old replies cannot trigger question'))
    monkeypatch.setattr(b, 'generate_nurture', lambda user, h, incoming, **k: contexts.append(h) or '挨拶を送ったんやな。')
    b._auto_reply('synthetic', state, history[-1]['text'], live=False)
    assert sent == ['挨拶を送ったんやな。'] and state['bot'] == 'on'
    assert all('以前の相談' not in r['text'] for r in contexts[0])


def test_new_consultation_still_reaches_its_normal_limit(monkeypatch):
    history = resumed_history()
    history[-1:-1] = [message('assistant', '今回の返信', '2020-02-10T10:00:40') for _ in range(b.FREE_REPLY_LIMIT)]
    state, sent = {'bot': 'on', 'note': ''}, []
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: sent.append(text) or True)
    monkeypatch.setattr(b, 'generate_ask_deeper', lambda *a: b.ASK_DEEPER)
    b._auto_reply('synthetic', state, history[-1]['text'], live=False)
    assert sent == [b.ASK_DEEPER] and state['bot'] == 'on'


@pytest.mark.parametrize('text', ['「視てほしい」——ちゃんと受け取ったで。',
                                 '『見て欲しい』、受けとったで。'])
def test_old_consent_acknowledgement_is_blocked_before_transport(text):
    assert b._plain_text(text) == ''


@pytest.mark.parametrize('incoming', [
    'それで別の相手ができていました',
    'その後も連絡はありません',
    'それで彼から連絡がありました',
    'もう疲れました',
    '勘で動くのは怖いです',
])
def test_after_choice_a_non_refusal_is_taken_as_yes(incoming):
    """★2026-09-10：二択の直後は「断りやなければ、視てほしい」で受ける（8月の設計）。

    9/9のPRはここを「明示の依頼だけ」に絞った。実データ25,568通で測ると
    購入サインが996件→223件（-78%）まで落ちる。落ちる中身が致命的やった：
      「現在の彼の気持ち、視てもらえますか？」「視てもらう場合いくらなんですか？」
      「みてからうごく」——どれも本人が答えとるのに None になっとった。

    元の設計の根拠はこれや。仕組みが自分から「どっちや」と聞いた以上、
    返ってきたもんは答えとして受けなあかん。語彙の穴で取りこぼした実害：
      ・石井希美さん(8/08) 二択に「みて」→ ひらがなが同意語に無く無言hold
      ・橋本明花さん(8/11) 65字の前向きな返事 → 30字の上限で落ちて無言hold

    ★代償は正直に書いておく。話の続きを書いた人にもオファーが出る。
      そこを止めたいなら、止めるべきは detect_signal やのうて、
      二択の直後に「答えか、話の続きか」を分ける判定を足す方や。
    """
    history = [message('assistant', b.ASK_DEEPER, '2020-03-01T10:00:00'),
               message('user', incoming, '2020-03-01T10:01:00')]
    assert b._canned_ask_deeper_just_sent(history)
    assert b.detect_signal(incoming, history) == 'purchase'


@pytest.mark.parametrize('incoming', ['視てほしいとは言っていません', '今は鑑定をお願いしません',
                                     '案内はいらないです', '料金についてはまだ考えたいです',
                                     # ★保留・お礼も「まだ是やない」。8月の拒否判定が拾う
                                     'はい、でもまだ決めていません', '少し考えたいです',
                                     'ありがとうございます'])
def test_a_clear_refusal_or_hold_after_choice_is_not_yes(incoming):
    """断り・保留・お礼だけの返事は、二択の直後でもオファーに繋げん。"""
    history = [message('assistant', b.ASK_DEEPER, '2020-03-01T10:00:00')]
    assert b.detect_signal(incoming, history) != 'purchase'


@pytest.mark.parametrize('incoming', ['みて', '後者です', 'お願いします',
                                     '自分の勘だと判断できません。お願いします',
                                     '料金を教えてください'])
def test_explicit_request_after_choice_still_gets_information(incoming):
    history = [message('assistant', b.ASK_DEEPER, '2020-03-01T10:00:00')]
    assert b.detect_signal(incoming, history) == 'purchase'


def test_answer_after_choice_reaches_the_offer(monkeypatch):
    """二択の直後の返事は、断りでなければオファーへ渡す（8月の設計）。"""
    incoming = 'それで別の相手ができていました'
    history = [message('assistant', '以前の返事', '2020-03-01T09:00:00') for _ in range(7)]
    history += [message('assistant', b.ASK_DEEPER, '2020-03-01T10:00:00'),
                message('user', incoming, '2020-03-01T10:01:00')]
    state, sent = {'bot': 'on', 'note': ''}, []
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: sent.append(text) or True)
    routed = []
    monkeypatch.setattr(b, '_route_offer', lambda *a: routed.append('offer'))
    monkeypatch.setattr(b, 'generate_ask_deeper', lambda *a: pytest.fail('do not immediately repeat choice'))
    monkeypatch.setattr(b, 'generate_nurture', lambda *a: 'その後の状況も話してくれたんやな。')
    b._auto_reply('synthetic', state, incoming, live=False)
    assert routed == ['offer'] and sent == []


@pytest.mark.parametrize('text', [
    '視てほしいとは言っていません', '視てほしくないです',
    '彼に「お願いします」と送りました', '友達が「鑑定してほしい」と言っていました',
    '「お願いします」', '「視てほしい',
    '料金についてはまだ考えたいです', '今は鑑定をお願いしません',
    '案内はいらないです', '彼の支払いが遅れています',
    '彼に料金を教えてと聞きました', '友人が鑑定を受けたいと言っています',
    'どうしたらいいですか', '彼にお願いします', '友達が鑑定を受けたいです',
    '彼の荷物はいつ届くのですか？',
])
def test_negations_quotes_and_reports_never_mean_purchase(text):
    history = [message('assistant', b.ASK_DEEPER, '2020-03-01')]
    assert b.detect_signal(text, history) != 'purchase'


@pytest.mark.parametrize('text', ['鑑定をお願いしたいです', '鑑定希望', '視てください',
    '料金を教えてください', '鑑定料はいくらですか？', '申し込みたいです',
    '有料ですか？', '鑑定書はいつ届くのですか？', 'いくらですか',
    '彼に「お願いします」と送りました。私は鑑定を受けたいです'])
def test_actual_requests_and_product_questions_remain_available(text):
    assert b.detect_signal(text, []) == 'purchase'


@pytest.mark.parametrize('count', [1, 3])
@pytest.mark.parametrize('incoming', ['視てほしいとは言っていません', '今はいいです'])
def test_no_automatic_offer_after_questions(monkeypatch, count, incoming):
    """はっきり断っとる人には、上限を越えてもオファーを出さん。

    ★2026-09-20：ここは前「二択を出したあとは、誰にもオファーを出さん」いう
      決まりやった。店主の判断で「二択のあと三通以内にオファーまで行く」に変えたんで、
      この約束が守るんは【はっきり断っとる人】だけになった。
      迷うとるだけの人（「どうしたらいいですか」）は、下のテストの通りオファーまで行く。
    """
    h = [message('assistant', '通常の返事', '2020-03-01') for _ in range(20)]
    h += [message('assistant', b.ASK_DEEPER, '2020-03-01') for _ in range(count)]
    h += [message('user', incoming, '2020-03-01')]
    state, sent = {'bot': 'on'}, []
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: h)
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: sent.append(text) or True)
    monkeypatch.setattr(b, '_route_offer', lambda *a: pytest.fail('no request'))
    monkeypatch.setattr(b, 'generate_ask_deeper', lambda *a: pytest.fail('no repeated permission question'))
    monkeypatch.setattr(b, 'generate_nurture', lambda *a, **k: '最新の相談内容への返事。')
    b._auto_reply('synthetic', state, incoming, live=False)
    assert sent == ['最新の相談内容への返事。'] and state['bot'] == 'on'


@pytest.mark.parametrize('second', ['通常の相談への返事。', 'あとで案内する', None])
def test_model_promise_is_retried_without_offer_or_handoff(monkeypatch, second):
    # ★二択の直後にせん。ここで見たいんは「モデルが『あとで案内する』と
    #   空約束したら、オファーもholdもせずに作り直す」ことだけや。
    h = [message('assistant', '前の相談への返事。', '2020-03-01'),
         message('user', 'その後は連絡がありません', '2020-03-01')]
    state, sent, attempts = {'bot': 'on'}, [], []
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: h)
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_diag_count', lambda *a: 1)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: sent.append(text) or True)
    monkeypatch.setattr(b, '_route_offer', lambda *a: pytest.fail('model is not the customer'))
    def generate(*args, **kwargs):
        attempts.append(kwargs)
        return 'あとで案内する' if len(attempts) == 1 else second
    monkeypatch.setattr(b, 'generate_nurture', generate)
    b._auto_reply('synthetic', state, h[-1]['text'], live=False)
    assert sent == (['通常の相談への返事。'] if second == '通常の相談への返事。' else [])
    assert len(attempts) == 2 and 'extra_system' in attempts[1]
    assert state['bot'] == 'on'


@pytest.mark.parametrize('incoming', ['鑑定希望', '料金を教えてください', '案内希望'])
def test_early_explicit_request_is_not_lost_to_old_keyword_gate(monkeypatch, incoming):
    h = [message('user', incoming, '2020-03-01')]
    state, routes = {'bot': 'on'}, []
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: h)
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_diag_count', lambda *a: 1)
    monkeypatch.setattr(b, '_offer_already_sent', lambda *a: False)
    monkeypatch.setattr(b, '_route_offer', lambda *a: routes.append(a))
    monkeypatch.setattr(b, 'generate_nurture', lambda *a: pytest.fail('answer explicit product request'))
    b._auto_reply('synthetic', state, incoming, live=False)
    assert len(routes) == 1


@pytest.mark.parametrize('incoming', ['勘で動きたくはない', '勘で動きたくない',
                                     '自分で決めたくないです', '自分の勘は信用できひん'])
def test_refusing_the_first_option_is_a_yes(incoming):
    """★2026-09-20（まりなさん）：二択の前者を断る返事は「視てほしい」や。

    「勘で動きたくはない」は、断り語（〜たくない）が入っとるだけで、
    中身は後者を選んどる。ここを断り扱いにして10往復以上オファーが出んかった。
    """
    history = [message('assistant', b.ASK_DEEPER, '2020-03-01T10:00:00')]
    assert b.detect_signal(incoming, history) == 'purchase'


@pytest.mark.parametrize('incoming', ['自分で動きます', '勘で動いてみます'])
def test_choosing_the_first_option_is_still_not_a_yes(incoming):
    """前者を【選んだ】返事は、今までどおりオファーに繋げん。"""
    history = [message('assistant', b.ASK_DEEPER, '2020-03-01T10:00:00')]
    assert b.detect_signal(incoming, history) != 'purchase'


def test_offer_arrives_within_three_messages_of_the_choice(monkeypatch):
    """★2026-09-20（店主の判断）：二択→普通の返信→オファー。三通以内で届く。

    実害（まりなさん）：二択の答えを読み違えたあと、23往復してもオファーが出んかった。
    二択を出したら、そこから三通以内に必ずオファーまで行く形にする。
    """
    history = [message('assistant', '通常の返事', '2020-03-01') for _ in range(20)]
    history += [message('assistant', b.ASK_DEEPER, '2020-03-01'),
                message('assistant', '二択のあとの普通の返事', '2020-03-01'),
                message('user', 'どうしたらいいですか', '2020-03-01')]
    state, routed = {'bot': 'on', 'note': ''}, []
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_diag_count', lambda *a: 1)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: True)
    monkeypatch.setattr(b, '_route_offer', lambda *a: routed.append('offer'))
    monkeypatch.setattr(b, 'generate_ask_deeper', lambda *a: pytest.fail('二択は済んどる'))
    monkeypatch.setattr(b, 'generate_nurture', lambda *a, **k: pytest.fail('オファーの番や'))
    b._auto_reply('synthetic', state, 'どうしたらいいですか', live=False)
    assert routed == ['offer']


def test_minor_never_gets_the_offer_at_the_limit(monkeypatch):
    """未成年は、上限を越えても hold で止める（ここは変えてへん）。"""
    history = [message('assistant', '通常の返事', '2020-03-01') for _ in range(20)]
    history += [message('assistant', b.ASK_DEEPER, '2020-03-01'),
                message('assistant', '二択のあとの普通の返事', '2020-03-01'),
                message('user', 'どうしたらいいですか', '2020-03-01')]
    state = {'bot': 'on', 'note': '', 'me_birth': '2012-01-01'}
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_diag_count', lambda *a: 1)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: True)
    monkeypatch.setattr(b, '_route_offer', lambda *a: pytest.fail('未成年に売らん'))
    monkeypatch.setattr(b, 'generate_nurture', lambda *a, **k: '返事')
    b._auto_reply('synthetic', state, 'どうしたらいいですか', live=False)
    assert state['bot'] == 'hold'


@pytest.mark.parametrize('prior,should_assert', [(1, True), (4, True),
                                                 (0, False), (2, False), (5, False)])
def test_assert_slots_fire_on_the_2nd_5th_and_8th_reply(monkeypatch, prior, should_assert):
    """★2026-09-23（店主の判断）：2通目・5通目・8通目は言い当ての回にする。

    実測：彼への断定も質問も無い返信が全体の63%で、そこだけ相手の返信率が76%（他は96〜98%）。
    受け止めて終わるだけの回を、言い当てに替える。位置は固定（あとで効果を数えるため）。
    """
    history = [message('assistant', '前の返事', '2020-03-01') for _ in range(prior)]
    history += [message('user', 'そのあと連絡が来ました', '2020-03-01')]
    state = {'bot': 'on', 'note': '', 'me_birth': '1990-01-01', 'him_birth': '1988-05-05'}
    got = {}
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_diag_count', lambda *a: 1)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: True)
    monkeypatch.setattr(b, 'generate_nurture',
                        lambda user, h, incoming, **k: got.update(k) or '返事や。')
    b._auto_reply('synthetic', state, 'そのあと連絡が来ました', live=False)
    assert bool(got.get('extra_system')) is should_assert


def test_assert_slot_is_skipped_without_birth_dates(monkeypatch):
    """生年月日が無い相手には言い当てをやらん（性質の断定ができん）。"""
    history = [message('assistant', '前の返事', '2020-03-01')]
    history += [message('user', 'そのあと連絡が来ました', '2020-03-01')]
    state = {'bot': 'on', 'note': ''}
    got = {}
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_diag_count', lambda *a: 1)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: True)
    monkeypatch.setattr(b, 'generate_nurture',
                        lambda user, h, incoming, **k: got.update(k) or '返事や。')
    b._auto_reply('synthetic', state, 'そのあと連絡が来ました', live=False)
    assert not got.get('extra_system')


def test_the_8th_slot_comes_after_the_two_choice(monkeypatch):
    """8通目の言い当ては、二択を挟んだあとに来る（7通目で二択が先に出るため）。"""
    history = [message('assistant', '前の返事', '2020-03-01') for _ in range(7)]
    history += [message('assistant', b.ASK_DEEPER, '2020-03-01'),
                message('user', 'まだ迷っています', '2020-03-01')]
    state = {'bot': 'on', 'note': '', 'me_birth': '1990-01-01', 'him_birth': '1988-05-05'}
    got = {}
    monkeypatch.setattr(b.store, 'get_line_user', lambda *a: dict(state))
    monkeypatch.setattr(b.store, 'recent_line_chats', lambda *a, **k: list(history))
    monkeypatch.setattr(b.store, 'upsert_line_user', lambda uid, **k: state.update(k))
    monkeypatch.setattr(b, '_handle_code', lambda *a: False)
    monkeypatch.setattr(b, '_diag_count', lambda *a: 1)
    monkeypatch.setattr(b, '_send', lambda uid, token, text: True)
    monkeypatch.setattr(b, '_route_offer', lambda *a: None)
    monkeypatch.setattr(b, 'generate_ask_deeper', lambda *a: pytest.fail('二択は済んどる'))
    monkeypatch.setattr(b, 'generate_nurture',
                        lambda user, h, incoming, **k: got.update(k) or '返事や。')
    b._auto_reply('synthetic', state, 'まだ迷っています', live=False)
    assert bool(got.get('extra_system')) is True


def test_lead_reply_carries_the_diagnosis_url(monkeypatch):
    """★2026-09-24（店主の判断）：誘導する回は、診断のURLを必ず末尾に付ける。

    実測：返信の数は変わらんのに、ページ表示が691件から250件に落ちた。
    案内は99%入っとった。プロフィール→固定投稿→リンクの三段が越えられてへん。
    """
    from src import replies as rp
    prof = {"web_diag_url": "https://example.test/shindan"}
    out = rp._append_diag_url("彼の性質はこうや。下のリンクから生年月日を入れてみ。", prof)
    assert out.endswith("https://example.test/shindan?a=cr")
    assert out.count("http") == 1


def test_diag_url_is_not_doubled_and_needs_config():
    """本文にもうURLがある時は足さん。設定が無い時も足さん。"""
    from src import replies as rp
    already = "見てみ https://example.test/shindan?a=cr"
    assert rp._append_diag_url(already, {"web_diag_url": "https://example.test/shindan"}) == already
    assert rp._append_diag_url("案内の文", {}) == "案内の文"


def test_diag_url_carries_the_post_tag(monkeypatch):
    """2026-10-25：コメント返信の診断リンクに、どの投稿へのコメントかの印を付ける。"""
    from src import replies as rp
    prof = {"web_diag_url": "https://example.test/shindan"}
    monkeypatch.setattr(rp, "_SRC_BY_MEDIA", {"17900000000000001": "cr1590"})
    out = rp._append_diag_url("下のリンクから入れてみ。", prof, src=rp._diag_src("17900000000000001"))
    assert out.endswith("?a=cr1590")
    # 予約表に無い投稿は、投稿IDの末尾12桁。16字を超えん
    tag = rp._diag_src("18123456789012345678")
    assert tag.startswith("cr") and len(tag) <= 16 and tag.endswith("456789012345678"[-12:])
    # 投稿IDが分からん時は、今まで通り cr だけ
    assert rp._diag_src("") == "cr"


def test_reply_without_url_when_switched_off(monkeypatch):
    """2026-12-06：replies.attach_diag_url が false の時は、返信にURLを付けず、「下のリンク」も残さん。"""
    from src import replies as rp
    monkeypatch.setattr(rp, "load_config", lambda: {"replies": {"attach_diag_url": False}})
    assert rp._attach_url() is False
    out = rp._strip_urls("彼は慎重な人や。下のリンクから生年月日を入れてみ。\nhttps://example.test/shindan?a=cr1")
    assert "http" not in out and "下のリンク" not in out and "プロフィールのリンク" in out
    monkeypatch.setattr(rp, "load_config", lambda: {"replies": {}})
    assert rp._attach_url() is True


def test_reply_shapes_rotate():
    """2026-12-06：返信の形は続けて同じにならん。どの形でも二語と引きの指示は付く。"""
    from src import replies as rp
    rp._shape_i = None
    seen = [rp._next_shape() for _ in range(len(rp._SHAPES) * 2)]
    assert all(seen[i] != seen[i + 1] for i in range(len(seen) - 1))
    assert len(set(seen)) == len(rp._SHAPES)
    assert all("無料鑑定" in s and "生年月日" in s and "引き" in s for s in seen)

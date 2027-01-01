"""Run only in a disposable loopback-only namespace, using synthetic accounts."""
from http.server import ThreadingHTTPServer
import base64
import os
from pathlib import Path
import sys
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests_toy.test_kline_tea import Integration, server, stats, tea
from tests_toy.test_kline_release import Production


class Handler(server.CedarToyHandler):
    def do_GET(self):
        if self.path == '/':
            with patch.object(server, "_count_puzzle_box_saves", return_value=0):
                return super().do_GET()
        if self.path.startswith(tea.PAGE):
            return super().do_GET()
        self.send_error(404)

    def do_POST(self):
        if self.path.startswith(tea.PAGE):
            return super().do_POST()
        self.send_error(404)

    def log_message(self, *args):
        pass


def seed_stats(fixture):
    # Synthetic high-volume cohorts and calls in a historical window, independent
    # of the live clock, with mixed per-command and single-contributor groups.
    import sqlite3
    from datetime import datetime
    base = int(datetime(2025,12,30,tzinfo=stats.BJ).timestamp())
    with sqlite3.connect(fixture.runtime/fixture.mode/'analytics.sqlite') as db:
        for day in (0,1,7):
            for n in range(44):
                db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (base+day*86400,str(n),'ai','game_review','review',12560,1234567890,
                            1,'sync','game'+str(n)))
        db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (base,'0','ai','game_move','',3,60,1,'sync','game0'))
        db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (base,'other','ai','player_profiles','',1,30,0,'unlinked',''))

        for day in (-3, -2):
            db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (base+day*86400,'h','human','web.tea-social','',19,931,1,'unlinked',''))
        for cmd, size in (('player_profiles',300),('tea_board.feedback',172)):
            db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (base-3*86400,'ai1','ai',cmd,'',3,size,0,'unlinked',''))

        # A single selected day with later returns, including day seven.
        cohort = base - 20*86400
        for n in range(10):
            role, cmd = ("human","web.move") if n < 4 else ("ai","game_move")
            actor = f'cohort{n}'
            for day in (0,1,7):
                if (day == 1 and n >= 5) or (day == 7 and n >= 2):
                    continue
                feature = ("move_follow" if n == 4 else "move_plain") if role == "ai" else ""
                db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (cohort+day*86400,actor,role,cmd,feature,3,90,1,"sync",f'r{n}'))
            if n < 3:
                for offset in (60,120):
                    db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?)",
                               (cohort+offset,actor,role,"web.notes","notes",2,60,1,"unlinked",""))
            db.execute("INSERT INTO rounds VALUES(?,?,?,?,?,?,?,?)",
                       (f'r{n}',actor,list(stats.MODES)[n%4],(15,20,30,40)[n%4],cohort,cohort,10,int(n<7)))
        for n in range(2):
            db.execute("INSERT INTO rounds VALUES(?,?,?,?,?,?,?,?)",
                       (f'stale{n}',str(n),"sync",30,cohort-8*86400,cohort-7*86400,12,0))


def check(fixture, browser, origin):
    errors = []

    def page_for(uid, width):
        page = browser.new_page(viewport=dict(width=width, height=810), has_touch=width < 500,
                                is_mobile=width < 500, reduced_motion="reduce")
        page.set_default_timeout(40000)
        page.on("pageerror", lambda e: errors.append(str(e)[:100]))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
        page.goto(origin + stats.PAGE)
        page.evaluate("token=>localStorage.setItem('cedartoy_token',token)", fixture.tokens[uid])
        return page

    def shoot(page, name):
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        if os.getenv("KLINE_SCREENSHOTS"):
            page.screenshot(path=str(Path(os.environ["KLINE_SCREENSHOTS"])/(name+".png")))

    def home(player, uid, width):
        # Only the homepage and K-line endpoints reach the loopback server.
        # All unrelated 4399 endpoints, including auth/me, are fixture responses.
        def local(route):
            url = route.request.url
            if url == origin+'/' or url.startswith(origin+tea.PAGE):
                return route.continue_()
            if url == origin+'/api/auth/me':
                return route.fulfill(json={"user":{"id":uid,"username":"Sample","is_ai":0}})
            if url == origin+'/api/auth/favorites':
                return route.fulfill(json={"self":{"games":[]}})
            if url.startswith(origin+'/assets/icons/'):
                name = url.split('?',1)[0].rsplit('/',1)[-1]
                icon = Path('assets/icons') / name
                if icon.suffix in ('.svg','.png','.webp') and icon.is_file():
                    return route.fulfill(path=icon)
            return route.fulfill(status=404,body='')
        player.route('**/*',local)
        player.goto(origin+'/')
        player.wait_for_function("localStorage.getItem('cedartoy_user_id') !== null")
        card = player.locator('[data-game="kline_tea"].game-card')
        card.scroll_into_view_if_needed()
        assert card.count()==1
        card.locator('.card-open').click()
        if width < 500:
            player.locator('#drawerWatchButton').wait_for()
            assert not player.locator('#drawerRanks').is_visible()
            shoot(player,'drawer'+str(width))
            player.locator('#drawerWatchButton').click()
        player.wait_for_url(origin+tea.PAGE)

    def tab(page, section):
        button = page.locator('[data-view='+section+']')
        if page.viewport_size['width'] < 500:
            button.tap()
        else:
            button.press('Enter')
        page.locator('[data-view='+section+'][aria-pressed=true]').wait_for()

    def ready(page):
        page.locator('#export:enabled').wait_for()
        page.locator('#tables h2').first.wait_for()

    def snap(page, name, width):
        shoot(page, name+str(width))
        assert page.evaluate("""() => [...document.querySelectorAll('.heading,.panel,table,td,th,.definition')]
            .filter(e=>e.offsetWidth && getComputedStyle(e).visibility!=='hidden').every(e=>e.scrollWidth<=e.clientWidth+1)"""), name
        if width < 500:
            assert page.evaluate("""() => [...document.querySelectorAll('button,select,input,a,summary')]
                .filter(e=>e.offsetWidth).every(e=>e.offsetHeight>=44)"""), name

    def select_day(page, start, end):
        assert not page.locator('#range').count()
        assert page.locator('input[type=date]:visible').count() == 2
        page.locator('#start').fill(start)
        ready(page)
        page.locator('#end').fill(end)
        ready(page)
        a,b = [page.locator('#'+k).bounding_box() for k in ('start','end')]
        assert a['y']==b['y'] and abs(a['width']-b['width']) <= 1

    from datetime import datetime, timedelta
    seed_stats(fixture)

    # Exercise the pinned worker and original UI, including the new inline icon.
    for width,uid in ((360,11),(430,12),(1280,14)):
        player = page_for(uid,width)
        home(player,uid,width)
        frame = player.frame_locator('iframe')
        mode = frame.locator('#duel-tab')
        # The unbound fixture starts in solo once the initial roster has loaded.
        # Bound fixtures choose solo from the original mode picker.
        if uid != 12:
            frame.locator('#new-round:enabled').wait_for()
            mode.click()
            frame.locator('#solo-tab').click()
        frame.locator('#duel-tab[data-mode=solo]').wait_for()
        if fixture.mode == 'production':
            frame.locator('#new-round:enabled').wait_for()
            frame.locator('#day').click()
            frame.locator('[data-round-days="15"]').click()
        frame.locator('#new-round').click()
        frame.locator('#buy-or-hold').wait_for()
        shoot(player,'game'+str(width))
        gallery = frame.locator('#settlement-gallery')
        gallery.scroll_into_view_if_needed()
        icon = gallery.locator('.section-icon').bounding_box()
        sibling = frame.locator('#play-rules summary .section-icon').bounding_box()
        shoot(player,'gallery'+str(width))
        assert icon and sibling and abs(icon['x']-sibling['x']) < 2 and icon['width']==sibling['width'], (icon,sibling)
        if fixture.mode == 'production':
            def verify_art(selector, directory, key, attr='src'):
                node = frame.locator(f'{selector}[{attr}^="data:image/webp;"]')
                node.wait_for()
                encoded = node.get_attribute(attr).split(',', 1)[1]
                assert base64.b64decode(encoded) == (fixture.release/'art'/directory/(key+'.webp')).read_bytes()
                node.evaluate("async (el, attr) => { const img=new Image(); img.src=el.getAttribute(attr); await img.decode() }", attr)

            for _ in range(15):
                frame.locator('#sell-or-skip:enabled').click()
            verify_art('#award[open] #award-scores .card-head image', 'phone', 'human-idle', 'href')
            shoot(player,'settlement'+str(width))
            frame.locator('#award-close').click()
            gallery.click()
            def check_locked(expected):
                locked = frame.locator('#gallery-records .gallery-slot.gallery-locked')
                locked.filter(has_text='尚未获得').first.wait_for()
                assert locked.count() == expected
                assert not locked.locator('button,img,svg,figcaption,a').count()
                assert set(locked.all_text_contents()) == {'尚未获得'}

            check_locked(23)
            first = '.gallery-slot[data-card-id="idle"] .gallery-slot-art'
            frame.locator(first).scroll_into_view_if_needed()
            verify_art(first+' img', 'agent', 'human-idle')
            if width < 500:
                frame.locator(first).tap()
            else:
                frame.locator(first).press('Enter')
            verify_art('#gallery-image-dialog[open] #gallery-image', 'phone', 'human-idle')
            assert not frame.locator('#gallery-original').count()
            assert len(player.context.pages) == 1
            shoot(player,'original'+str(width))
            frame.locator('#gallery-image-close').click()
            frame.locator('[data-gallery-kind="duel"]').click()
            check_locked(36)
            frame.locator('[data-gallery-kind="watch"]').click()
            check_locked(24)
            frame.locator('#gallery-close').click()
        book = frame.locator('#play-rules + #feedback-open')
        assert frame.locator('#feedback-open').count() == 1
        assert book.bounding_box()['height'] >= 44
        assert not frame.locator('#play-rules[open]').count()
        if width < 500:
            book.tap()
        else:
            book.press('Enter')
        frame.locator('#feedback-dialog[open]').wait_for()
        if width != 1280:
            player.close()
    frame.locator('#feedback-body').fill("这是一条主动提交的测试意见。"+"ABC"*48)
    frame.locator('#feedback-send').click()
    frame.locator('.tea-mine summary').wait_for()
    assert '待回复' in frame.locator('.tea-mine').inner_text()
    player.close()

    for width in (360,430,1280):
        page = page_for(11,width)
        page.goto(origin+stats.PAGE)
        ready(page)
        assert not page.locator('#mode').is_visible()
        assert not page.locator('.scroll').count()
        today = datetime.now(stats.BJ).date()
        assert page.locator('#start').input_value() == (today - timedelta(days=6)).isoformat()
        assert page.locator('#end').input_value() == today.isoformat()
        snap(page,'summary',width)
        assert not page.locator('#tables details').count()
        assert page.locator('.heading #export').is_visible()
        assert page.evaluate("""() => {
            const [title, button, back] = [...document.querySelectorAll('.heading h1, #export, .heading a')]
                .map(e=>e.getBoundingClientRect());
            return title.right < button.left && button.right < back.left &&
                   button.top === back.top && title.bottom <= button.bottom;
        }""")
        export_box = page.locator('#export').bounding_box()
        select_day(page,'2025-12-10','2025-12-10')
        assert page.locator('.players .total td').all_text_contents() == ['10','10','50.0%','20.0%']
        assert page.locator('.features tr').filter(has_text='个人笔记').locator('td').all_text_contents() == ['3','30.0%']
        follow = page.locator('.features tr').filter(has_text='连续委托')
        assert follow.locator('td').all_text_contents() == ['1','16.7%']
        assert '成功落子的小机（6 人）' in page.locator('.features .note').inner_text()
        assert follow.evaluate("r => [...r.cells].every(c => c.scrollWidth <= c.clientWidth + 1)")
        assert page.locator('.rounds td').all_text_contents() == ['10','7','70.0%']
        snap(page,'players',width)
        page.get_by_role('button',name='第7日回访率说明').click()
        assert '超出结束日期' in page.locator('#metric-help').inner_text()
        page.keyboard.press('Escape')
        assert not page.locator('#metric-help').count()
        page.locator('#end').fill('2026-01-06')
        ready(page)
        page.locator('#start').fill('2025-12-30')
        ready(page)
        assert page.locator('.players .total td').all_text_contents() == ['44','44','100.0%','100.0%']
        assert follow.locator('td').all_text_contents() == ['—','—']
        snap(page,'crossyear',width)
        tab(page,'calls')
        ready(page)
        assert page.locator('#export').bounding_box() == export_box
        assert page.locator('#mode option').all_text_contents() == ['全部玩法','自己玩','小机玩','一起翻','结算见']
        assert page.locator('#start').input_value() == '2025-12-30'
        assert page.locator('#end').input_value() == '2026-01-06'
        def totals():
            return page.locator('.calls .total td').evaluate_all("cells=>cells.map(c=>c.lastChild.textContent)")
        assert totals()[:3] == [str(44*3*12560+4),'44','37680.07']
        assert 'player_profiles' in page.locator('.calls').inner_text()
        assert not page.locator('#tables details').count()
        select_day(page,'2025-12-27','2025-12-27')
        assert totals() == ['6','0','—','78.7','472']
        calls = page.locator('.calls').inner_text()
        assert 'player_profiles' in calls and 'tea_board.feedback' in calls
        assert all(x not in calls for x in ('web.', '网页请求', '未关联', '公共及其他操作'))
        snap(page,'tools',width)
        page.locator('#end').fill('2025-12-28')
        ready(page)
        page.locator('#start').fill('2025-12-28')
        ready(page)
        assert totals() == ['0','0','—','—','—'] and not page.locator('.calls tbody tr:not(.total)').count()
        page.locator('#end').fill('2026-01-06')
        ready(page)
        page.locator('#start').fill('2025-12-30')
        ready(page)
        page.locator('#mode').select_option('sync')
        ready(page)
        assert 'player_profiles' not in page.locator('#tables').inner_text()
        assert totals()[1]=='44'
        assert '—' in page.locator('.calls').inner_text()
        assert page.locator('#tables').inner_text().count('样本不足') == 1
        assert '162962961480' in page.locator('.calls').inner_text()
        snap(page,'calls',width)
        page.locator('#mode').select_option('independent')
        ready(page)
        assert not page.locator('.calls tbody tr:not(.total)').count()
        snap(page,'empty',width)
        page.locator('#end').fill('2020-01-01')
        page.get_by_text('请检查日期',exact=False).wait_for()
        assert page.locator('#export').is_disabled()
        snap(page,'invalid',width)
        page.locator('#end').fill('2025-12-30')
        ready(page)
        page.locator('#mode').select_option('sync')
        ready(page)
        with page.expect_download() as download:
            page.locator('#export').click()
        assert download.value.failure() is None
        csv = download.value.path().read_text()
        assert '每日游玩' not in csv and '玩家统计' in csv and '对局统计' in csv
        assert '一起翻' in csv and '2025-12-30' in csv and '测试意见' not in csv
        assert '连续委托,—,—' in csv
        assert 'player_profiles' not in csv and 'web.' not in csv and 'game_review' in csv and 'game_move' in csv
        assert f'合计,{44*12560+3},44,12560.07,' in csv

        tab(page,'feedback')
        assert not page.locator('#toolbar').is_visible()
        assert not page.locator('#export').is_visible()
        line = page.locator('#feedback-list summary').first
        line.wait_for()
        snap(page,'book',width)
        line.press('Enter')
        area = page.locator('#feedback-list textarea').first
        reply = '谢谢反馈，已记录。'+'回复ABC'*86
        area.fill(reply)
        send = page.get_by_role('button',name='发送回复')
        assert send.bounding_box()['y']+send.bounding_box()['height'] <= page.viewport_size['height']
        snap(page,'reply',width)
        tab(page,'play')
        ready(page)
        assert not area.is_visible()
        tab(page,'calls')
        ready(page)
        assert page.locator('#mode').input_value()=='sync'
        assert page.locator('#end').input_value()=='2025-12-30'
        tab(page,'feedback')
        assert area.input_value()==reply
        page.once('dialog',lambda d:d.dismiss())
        page.get_by_role('button',name='结单',exact=True).click()
        assert area.input_value()==reply
        if width==1280:
            send.click()
            page.get_by_text('回复已发送。').wait_for()
            line.click()
            page.once("dialog",lambda d:d.accept())
            page.get_by_role('button',name='结单',exact=True).click()
            page.get_by_text('已结单。').wait_for()
            assert not page.locator('#feedback-list textarea').count()
        else:
            with patch.dict(os.environ, {"KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":""}):
                tab(page,'play')
                ready(page)
                assert not page.locator('#feedback-list textarea').count()
                assert not page.locator('[data-view=feedback]').is_visible()
            tab(page,'calls')
            tab(page,'feedback')
            line.click()
            assert area.input_value()==''
        page.route('**/author-stats/stats',lambda r:r.fulfill(status=503,body='{}'),times=1)
        tab(page,'calls')
        page.locator('#retry').wait_for()
        snap(page,'error',width)
        page.locator('#retry').click()
        ready(page)
        page.close()

    fixture.web("/api/tea-social",dict(action="board",board_action="feedback",body="待处理", client_id="new"),14)
    for width in (360,430,1280):
        with patch.dict(os.environ, {"KLINE_TEA_AUTHOR_USER_IDS":"","KLINE_TEA_FEEDBACK_AUTHOR_USER_IDS":""}):
            admin = page_for(12,width)
            admin.goto(origin+stats.PAGE)
            ready(admin)
            tab(admin,'feedback')
            admin.locator('#feedback-list summary').first.click()
            assert not admin.locator('#feedback-list form').count()
            admin.locator('#feedback-list summary').last.click()
            assert '谢谢反馈' in admin.locator('#feedback-list').inner_text()
            snap(admin,'admin',width)
            admin.close()
            player = page_for(14,width)
            player.goto(origin+stats.PAGE)
            player.get_by_text("当前账号无权查看",exact=False).wait_for()
            assert not player.locator('#report').is_visible()
            player.goto(origin+tea.PAGE)
            frame = player.frame_locator('iframe')
            frame.locator('#play-rules + #feedback-open').click()
            frame.locator('.tea-mine summary',has_text='已结单').click()
            assert '谢谢反馈' in frame.locator('.tea-mine').inner_text()
            shoot(player,'player'+str(width))
            player.close()
    with patch.dict(os.environ, {"KLINE_TEA_AUTHOR_USER_IDS":""}):
        page = page_for(11,430)
        page.goto(origin+stats.PAGE)
        page.locator('#feedback-list summary').first.click()
        assert not page.locator('#tabs').is_visible()
        assert not page.locator('#toolbar').is_visible()
        assert not page.locator('#export').is_visible()
        page.locator('textarea').first.fill('不可跨账号显示的草稿')
        page.evaluate("""newToken => {
          localStorage.setItem('cedartoy_token',newToken);
          dispatchEvent(new StorageEvent('storage',{key:'cedartoy_token'}));
        }""",fixture.tokens[12])
        ready(page)
        tab(page,'feedback')
        page.locator('#feedback-list summary').first.wait_for()
        assert not page.locator('#feedback-list form').count()
        page.close()
    assert not errors, errors
    print('360/430/1280 game, gallery, filters, cohorts, errors, CSV, drafts, roles and replies passed')


def check_private(fixture, browser, origin):
    """Keep the full offline review suite above, then switch to a fresh preview store."""
    fixture.private_preview()
    fixture.web("/api/tea-social", dict(action="board", board_action="feedback",
                                       body="仅限隔离测试", client_id="preview"))
    for width in (360, 430, 1280):
        mobile = width < 500
        page = browser.new_page(viewport=dict(width=width, height=850), has_touch=mobile,
                                is_mobile=mobile, reduced_motion="reduce")
        if width == 360:
            # Apply to top-level documents and every opaque srcdoc frame.
            page.add_init_script("delete Crypto.prototype.randomUUID; delete AbortSignal.timeout;")
        page.set_default_timeout(60000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)[:100]))

        def user(uid):
            return dict(id=uid, username="Sample", is_ai=0, is_admin=uid in (11, 12))

        def local(route):
            url = route.request.url
            if url == origin + "/" or url.startswith(origin + tea.PAGE):
                return route.continue_()
            if url == origin + "/api/auth/login":
                return route.fulfill(json=dict(user=user(11), token=fixture.tokens[11]))
            if url == origin + "/api/auth/me":
                auth = route.request.headers.get("authorization")
                uid = next((k for k, v in fixture.tokens.items() if auth == "Bearer " + v), None)
                return route.fulfill(json=dict(user=user(uid)))
            if url == origin + "/api/auth/favorites":
                return route.fulfill(json={"self":{"games":[]}})
            return route.fulfill(status=404, body="")

        def switch(uid):
            page.evaluate("""t => {
              localStorage.setItem('cedartoy_token', t);
              dispatchEvent(new StorageEvent('storage', {key:'cedartoy_token'}));
            }""", fixture.tokens[uid])

        page.route("**/*", local)
        page.goto(origin + "/")
        card = page.locator('.game-card[data-game="kline_tea"]')
        assert not card.count()
        page.locator("#loginOpen").click()
        page.fill("#loginUser", "Sample")
        page.fill("#loginPass", "fixture-only")
        page.locator("#loginSubmit").click()
        card.wait_for()
        page.reload()
        card.wait_for()
        assert card.count() == 1 and "历史盲 K · 模拟交易" in card.inner_text()
        assert card.locator("[data-favorite]").count() == 1
        switch(12)  # another human administrator
        card.wait_for(state="detached")
        page.wait_for_function("localStorage.cedartoy_user_id==='12'")
        fixture.invite_authors()
        switch(14)  # invited human, no site privileges
        card.wait_for()
        assert card.locator("[data-favorite]").count() == 1
        assert not page.locator('#authArea a[href="/admin"]').count()
        assert page.evaluate("privateCard.metric") == 0
        fixture.authors.unlink()
        page.evaluate("refreshPrivateCard()")
        card.wait_for(state="detached")
        switch(11)
        card.wait_for()
        entry = card.locator(".card-open")
        if mobile:
            entry.tap()
            assert page.locator("#drawerWatchButton").bounding_box()["height"] >= 44
        else:
            entry.focus()
        if width == 360:
            assert page.locator("#drawerMetric").inner_text() == "0"
            fixture.rpc("game_start", {"mode":"agent_solo", "trading_days":15})
            page.evaluate("refreshPrivateCard()")
        for prefix in ("drawer", "detail"):
            assert page.locator(f"#{prefix}MetricLabel").text_content() == "存档数"
            assert page.locator(f"#{prefix}Metric").text_content() == "1"
        page.locator("[data-game-stats]:visible").first.click()
        page.locator("#export:enabled").wait_for()
        page.locator("[data-view=calls]").click()
        page.locator("#mode:visible").wait_for()
        page.locator("[data-view=feedback]").click()
        page.locator("#feedback-list summary").first.click()
        assert "只读" in page.locator("#privacy").inner_text()
        assert not page.locator("#feedback-list form").count()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        if width == 360:
            fixture.marker.touch(mode=0o600)
            try:
                page.reload()
                page.locator("#export:enabled").wait_for()
                page.locator("[data-view=feedback]").tap()
                page.locator("#feedback-list summary").first.tap()
                page.locator("textarea:visible").fill("手机试用答复")
                page.locator(".send:visible").tap()
                page.get_by_text("回复已发送。").wait_for()
                page.locator("#feedback-list summary").first.tap()
                assert page.locator(".reply").count() == 1
                page.once("dialog", lambda dialog: dialog.accept())
                page.get_by_role("button", name="结单").tap()
                page.get_by_text("已结单。", exact=True).wait_for()
            finally:
                fixture.marker.unlink()
        switch(12)
        page.locator("#report").wait_for(state="hidden")
        page.goto(origin + "/")
        switch(11)
        card.wait_for()
        if mobile:
            entry.tap()
            page.locator("#drawerWatchButton").tap()
        else:
            entry.press("Enter")
        frame = page.frame_locator("iframe")
        frame.locator("#new-round:enabled:visible, #buy-or-hold:visible").first.wait_for()
        if not frame.locator("#duel-tab[data-mode=solo]").count():
            frame.locator("#duel-tab").click()
            frame.locator("#solo-tab").click()
        frame.locator("#duel-tab[data-mode=solo]").wait_for()
        # The same human may already have a round from a narrower viewport.
        frame.locator("#new-round:enabled:visible, #buy-or-hold:visible").first.wait_for()
        if frame.locator("#new-round").is_visible():
            frame.locator("#new-round").click()
        frame.locator("#buy-or-hold").wait_for()
        if width == 360:
            frame.locator("#settlement-gallery").evaluate("el=>el.click()")
            thumb = frame.locator('.gallery-slot-art img[src^="data:image/webp"]').first
            thumb.wait_for()
            thumb.tap()
            large = frame.locator('#gallery-image[src^="data:image/webp"]')
            large.wait_for()
            large.evaluate("img=>img.decode()")
            frame.locator("#gallery-original").tap()
            large.wait_for()
            large.evaluate("img=>img.decode()")
        switch(12)
        page.locator("iframe").wait_for(state="detached")
        page.goto(origin + stats.PAGE)
        page.get_by_text("入口不可用", exact=False).wait_for()
        assert not page.locator("#report").count()
        assert not errors, errors
        page.close()
    print("360/430/1280 private login, account switch, read-only management and game passed")


def main():
    from playwright.sync_api import sync_playwright
    if sys.argv[1:] not in ([], ['--production']):
        sys.exit('Usage: check_kline_tea_browser.py [--production]')
    case = Production if sys.argv[1:] else Integration
    case.setUpClass()
    fixture = case()
    try:
        fixture.setUp()
        with ThreadingHTTPServer(("127.0.0.1",0),Handler) as httpd, sync_playwright() as driver:
            threading.Thread(target=httpd.serve_forever,daemon=True).start()
            browser=driver.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"),headless=True)
            try:
                origin = "http://127.0.0.1:"+str(httpd.server_port)
                check(fixture, browser, origin)
                if case is Production:
                    print("Production settlement, thumbnails and original images passed")
                elif os.geteuid() == 0:
                    check_private(fixture, browser, origin)
                else:
                    print("Skipped private configuration test (requires a root-owned temporary file)")
            finally:
                browser.close()
                httpd.shutdown()
    finally:
        fixture.doCleanups()
        case.doClassCleanups()


if __name__ == "__main__":
    main()

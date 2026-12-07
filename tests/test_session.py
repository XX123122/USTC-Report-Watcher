from unittest.mock import Mock
import pytest
from ustc_report_watcher.auth import AuthExpired, StructureError, api_session_state, recover_session
from ustc_report_watcher.fetcher import Batch, fetch_with_session, fetch_attempt
from ustc_report_watcher.auth import open_login_page


def state(value='old'):
    return {'cookies': [{'name':'session','value':value,'domain':'yjs1.ustc.edu.cn','path':'/'}],
            'origins':[{'origin':'https://id.ustc.edu.cn','localStorage':[{'name':'auth','value':'fixture'}],
                        'indexedDB':[{'name':'fixture-db','version':1,'stores':[]}]}]}


def test_api_cookie_rotation_preserves_indexed_db_and_deletions():
    original = state()
    updated = api_session_state(original, {'cookies':[], 'origins':[]})
    assert updated['cookies'] == []
    assert updated['origins'] == original['origins']
    assert original['cookies']  # No mutation, no reintroduction of deleted cookies.


def test_success_persists_rotated_cookie(config, monkeypatch):
    updated = state('rotated')
    monkeypatch.setattr('ustc_report_watcher.fetcher.fetch_attempt', lambda *args: (Batch([]),updated))
    save = Mock()
    recovery = Mock()
    monkeypatch.setattr('ustc_report_watcher.fetcher.save_secret',save)
    monkeypatch.setattr('ustc_report_watcher.fetcher.recover_session',recovery)
    batch = fetch_with_session(config,{},None,state())
    save.assert_called_once_with(config.path('auth_state'), updated)
    recovery.assert_not_called()
    assert batch.health['session_recovered'] is False


def test_expiry_recovers_once_then_validates_before_saving(config, monkeypatch):
    original, recovered, updated = state(),state('recovered'),state('fresh')
    attempt = Mock(side_effect=[AuthExpired('expired'),(Batch([]),updated)])
    recovery = Mock(return_value=recovered)
    save = Mock()
    monkeypatch.setattr('ustc_report_watcher.fetcher.fetch_attempt',attempt)
    monkeypatch.setattr('ustc_report_watcher.fetcher.recover_session',recovery)
    monkeypatch.setattr('ustc_report_watcher.fetcher.save_secret',save)
    batch = fetch_with_session(config,{},None,original)
    assert attempt.call_args_list[0].args[-1] == original
    assert attempt.call_args_list[1].args[-1] == recovered
    recovery.assert_called_once()
    save.assert_called_once_with(config.path('auth_state'), updated)
    assert batch.health['session_recovered'] is True


@pytest.mark.parametrize('error',[AuthExpired('still expired'),StructureError('invalid data')])
def test_recovery_does_not_save_or_loop_on_failed_validation(config, monkeypatch, error):
    attempt = Mock(side_effect=[AuthExpired('expired'),error])
    recovery = Mock(return_value=state('candidate'))
    save = Mock()
    monkeypatch.setattr('ustc_report_watcher.fetcher.fetch_attempt',attempt)
    monkeypatch.setattr('ustc_report_watcher.fetcher.recover_session',recovery)
    monkeypatch.setattr('ustc_report_watcher.fetcher.save_secret',save)
    with pytest.raises(type(error)):
        fetch_with_session(config,{},None,state())
    assert attempt.call_count == 2
    recovery.assert_called_once()
    save.assert_not_called()


def test_expired_sso_preserves_disk_session(config, monkeypatch):
    monkeypatch.setattr('ustc_report_watcher.fetcher.fetch_attempt',Mock(side_effect=AuthExpired('expired')))
    monkeypatch.setattr('ustc_report_watcher.fetcher.recover_session',Mock(side_effect=AuthExpired('login needed')))
    save = Mock()
    monkeypatch.setattr('ustc_report_watcher.fetcher.save_secret',save)
    with pytest.raises(AuthExpired):
        fetch_with_session(config,{},None,state())
    save.assert_not_called()


def test_disable_recovery_and_no_recovery_for_other_errors(config, monkeypatch):
    config['fetch']['auto_recover_session'] = False
    attempt = Mock(side_effect=AuthExpired('expired'))
    recovery = Mock()
    monkeypatch.setattr('ustc_report_watcher.fetcher.fetch_attempt',attempt)
    monkeypatch.setattr('ustc_report_watcher.fetcher.recover_session',recovery)
    with pytest.raises(AuthExpired):
        fetch_with_session(config,{},None,state())
    config['fetch']['auto_recover_session'] = True
    attempt.side_effect = StructureError('not an auth error')
    with pytest.raises(StructureError):
        fetch_with_session(config,{},None,state())
    recovery.assert_not_called()


def test_dry_run_does_not_save_session(config, monkeypatch):
    monkeypatch.setattr('ustc_report_watcher.fetcher.fetch_attempt',lambda *args: (Batch([]),state('fresh')))
    save = Mock()
    monkeypatch.setattr('ustc_report_watcher.fetcher.save_secret',save)
    fetch_with_session(config,{},None,state(),persist=False)
    save.assert_not_called()


def test_api_attempt_reads_latest_cookie_jar_and_closes_context(config, monkeypatch):
    playwright = Mock()
    request = playwright.request.new_context.return_value
    request.storage_state.return_value = {'cookies':[], 'origins':[]}
    monkeypatch.setattr('ustc_report_watcher.fetcher.ApiFetcher',Mock(return_value=Mock(fetch=Mock(return_value=Batch([])))))
    batch, updated = fetch_attempt(config,{'api':{'url':'observed'}},playwright,state())
    assert updated['origins'] == state()['origins']
    assert updated['cookies'] == []
    request.dispose.assert_called_once()


def test_sso_navigation_has_host_allowlist_and_no_form_submission(config):
    playwright = Mock()
    browser = playwright.chromium.launch.return_value
    context = browser.new_context.return_value
    context.new_page.return_value.goto.return_value.status = 200
    context.new_page.return_value.url = 'https://yjs1.ustc.edu.cn/gsapp/portal'
    context.storage_state.return_value = state('candidate')
    assert recover_session(playwright,config,state()) == state('candidate')
    handler = context.route.call_args.args[1]
    for url, allowed in [('https://id.ustc.edu.cn/cas/login',True),('https://yjs1.ustc.edu.cn/gsapp',True),
                         ('https://passport.ustc.edu.cn/login',True),
                         ('https://passport.ustc.edu.cn.attacker.example/login',False),
                         ('http://passport.ustc.edu.cn/login',False),
                         ('https://id.ustc.edu.cn.attacker.example/',False),('http://id.ustc.edu.cn/',False),
                         ('https://user@id.ustc.edu.cn/',False)]:
        route = Mock()
        route.request.url = url
        handler(route)
        (route.continue_ if allowed else route.abort).assert_called_once()
    page = context.new_page.return_value
    page.fill.assert_not_called()
    page.click.assert_not_called()
    browser.close.assert_called_once()


def test_sso_timeout_closes_browser_without_exporting_state(config):
    playwright = Mock()
    browser = playwright.chromium.launch.return_value
    context = browser.new_context.return_value
    context.new_page.return_value.goto.return_value.status = 200
    context.new_page.return_value.wait_for_url.side_effect = TimeoutError('private-url')
    with pytest.raises(AuthExpired,match='自动续接未完成') as error:
        recover_session(playwright,config,state())
    assert 'private-url' not in str(error.value)
    browser.close.assert_called_once()
    context.storage_state.assert_not_called()


def test_recovery_rejects_forbidden_portal_before_accepting_candidate(config):
    playwright = Mock()
    browser = playwright.chromium.launch.return_value
    context = browser.new_context.return_value
    context.new_page.return_value.goto.return_value.status = 403
    with pytest.raises(AuthExpired):
        recover_session(playwright,config,state())
    context.storage_state.assert_not_called()
    browser.close.assert_called_once()


@pytest.mark.parametrize('fresh', [False, True])
def test_login_can_skip_saved_state_without_deleting_it(config, monkeypatch, fresh):
    saved = config.path('auth_state')
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b'original-encrypted-session')
    load = Mock(return_value=state())
    monkeypatch.setattr('ustc_report_watcher.auth.require_session', load)
    browser, capture = Mock(), Mock()
    context, page = open_login_page(browser, config, capture, fresh=fresh)
    if fresh:
        browser.new_context.assert_called_once_with()
        load.assert_not_called()
    else:
        browser.new_context.assert_called_once_with(storage_state=state())
        load.assert_called_once_with(saved)
    context.on.assert_called_once_with('response', capture)
    assert page is context.new_page.return_value
    assert saved.read_bytes() == b'original-encrypted-session'


def test_login_redirect_loop_retries_in_empty_context(config, monkeypatch):
    saved = config.path('auth_state')
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b'original-encrypted-session')
    monkeypatch.setattr('ustc_report_watcher.auth.require_session', Mock(return_value=state()))
    old, clean = Mock(), Mock()
    old.new_page.return_value.goto.side_effect = RuntimeError('Page.goto: net::ERR_TOO_MANY_REDIRECTS')
    browser = Mock()
    browser.new_context.side_effect = [old, clean]
    capture = Mock()
    context, page = open_login_page(browser, config, capture)
    assert context is clean
    assert page is clean.new_page.return_value
    old.close.assert_called_once()
    assert browser.new_context.call_args_list[0].kwargs == {'storage_state': state()}
    assert browser.new_context.call_args_list[1].kwargs == {}
    clean.on.assert_called_once_with('response', capture)
    clean.close.assert_not_called()
    assert saved.read_bytes() == b'original-encrypted-session'


def test_login_does_not_repeat_redirect_loop_in_fresh_context(config):
    browser = Mock()
    context = browser.new_context.return_value
    context.new_page.return_value.goto.side_effect = RuntimeError('net::ERR_TOO_MANY_REDIRECTS private-url')
    with pytest.raises(AuthExpired, match='全新会话仍出现重定向循环') as error:
        open_login_page(browser, config, Mock(), fresh=True)
    assert 'private-url' not in str(error.value)
    browser.new_context.assert_called_once_with()
    context.close.assert_called_once()
    assert not config.path('auth_state').exists()


def test_login_network_failure_does_not_trigger_cookie_reset(config, monkeypatch):
    saved = config.path('auth_state')
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b'original-encrypted-session')
    monkeypatch.setattr('ustc_report_watcher.auth.require_session', Mock(return_value=state()))
    browser = Mock()
    context = browser.new_context.return_value
    context.new_page.return_value.goto.side_effect = TimeoutError('network timeout')
    with pytest.raises(TimeoutError):
        open_login_page(browser, config, Mock())
    browser.new_context.assert_called_once_with(storage_state=state())
    context.close.assert_called_once()
    assert saved.read_bytes() == b'original-encrypted-session'


def test_login_closes_browser_when_navigation_fails(config, monkeypatch):
    from ustc_report_watcher.auth import login
    playwright = Mock()
    manager = Mock()
    manager.__enter__ = Mock(return_value=playwright)
    manager.__exit__ = Mock(return_value=False)
    monkeypatch.setattr('playwright.sync_api.sync_playwright', Mock(return_value=manager))
    monkeypatch.setattr('ustc_report_watcher.browser_connection.open_login_page', Mock(side_effect=AuthExpired('failed')))
    with pytest.raises(AuthExpired):
        login(config, fresh=True)
    playwright.chromium.launch.return_value.close.assert_called_once()


def test_cli_fresh_login_option_reaches_login(config, monkeypatch):
    from ustc_report_watcher.cli import main
    login = Mock(return_value=0)
    monkeypatch.setattr('ustc_report_watcher.auth.login', login)
    assert main(['--config', str(config.file), 'login', '--fresh', '--timeout', '120']) == 0
    assert login.call_args.args[1] == 120
    assert login.call_args.kwargs == {'fresh': True, 'cdp_endpoint': None}

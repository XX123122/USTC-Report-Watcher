from unittest.mock import Mock
import pytest

from ustc_report_watcher.auth import AuthExpired
from ustc_report_watcher.browser_connection import edge_endpoint, login_connection, school_state


def test_discovers_actual_edge_port_from_default_profile(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    port_file = tmp_path / 'Microsoft/Edge/User Data/DevToolsActivePort'
    port_file.parent.mkdir(parents=True)
    port_file.write_text('54832\n/devtools/browser/test-browser-id\n', encoding='utf-8')
    assert edge_endpoint() == 'ws://127.0.0.1:54832/devtools/browser/test-browser-id'


@pytest.mark.parametrize('content', ['', 'not-a-port', '0\n/devtools/browser/a',
                                      '65536\n/devtools/browser/a', '9222\nhttps://untrusted.example/'])
def test_invalid_port_file_cannot_redirect_connection(tmp_path, monkeypatch, content):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    port_file = tmp_path / 'Microsoft/Edge/User Data/DevToolsActivePort'
    port_file.parent.mkdir(parents=True)
    port_file.write_text(content, encoding='utf-8')
    with pytest.raises(AuthExpired, match='尚未开放调试连接'):
        edge_endpoint()


@pytest.mark.parametrize('endpoint', ['https://remote.example:9222', 'http://127.0.0.1',
                                     'http://127.0.0.1:0', 'http://user@127.0.0.1:9222',
                                     'http://127.0.0.1.attacker.example:9222',
                                     'http://127.0.0.1:9222/?token=private'])
def test_only_loopback_debug_endpoints_are_allowed(endpoint):
    with pytest.raises(ValueError, match='本机'):
        edge_endpoint(endpoint)


def test_shared_login_uses_default_context_and_keeps_user_browser_open(config):
    config['browser'].update(login_mode='existing', cdp_endpoint='http://127.0.0.1:9222')
    playwright, capture = Mock(), Mock()
    browser, context = Mock(), Mock()
    browser.contexts = [context]
    playwright.chromium.connect_over_cdp.return_value = browser
    with login_connection(playwright, config, capture) as connection:
        assert connection.shared
        assert connection.context is context
        assert connection.page is context.new_page.return_value
    playwright.chromium.launch.assert_not_called()
    browser.new_context.assert_not_called()
    browser.close.assert_not_called()
    context.close.assert_not_called()
    context.remove_listener.assert_called_once_with('response', capture)


def test_cdp_failure_never_silently_launches_another_browser(config):
    playwright = Mock()
    playwright.chromium.connect_over_cdp.side_effect = RuntimeError('private connection details')
    with pytest.raises(AuthExpired, match='无法连接当前 Edge') as error:
        with login_connection(playwright, config, Mock(), endpoint='http://127.0.0.1:9222'):
            pytest.fail('connection must fail')
    assert 'private connection details' not in str(error.value)
    playwright.chromium.launch.assert_not_called()


def test_shared_navigation_failure_removes_listener_without_closing_browser(config):
    playwright, browser, context, capture = Mock(), Mock(), Mock(), Mock()
    browser.contexts = [context]
    playwright.chromium.connect_over_cdp.return_value = browser
    context.new_page.return_value.goto.side_effect = RuntimeError('net::ERR_TOO_MANY_REDIRECTS')
    with pytest.raises(RuntimeError):
        with login_connection(playwright, config, capture, endpoint='http://127.0.0.1:9222'):
            pytest.fail('navigation must fail')
    context.remove_listener.assert_called_once_with('response', capture)
    context.close.assert_not_called()
    browser.close.assert_not_called()


def test_fresh_login_does_not_clear_the_existing_browser(config, monkeypatch):
    config['browser']['login_mode'] = 'existing'
    playwright = Mock()
    context, page = Mock(), Mock()
    monkeypatch.setattr('ustc_report_watcher.browser_connection.open_login_page', Mock(return_value=(context, page)))
    with login_connection(playwright, config, Mock(), fresh=True) as connection:
        assert not connection.shared
    playwright.chromium.connect_over_cdp.assert_not_called()
    playwright.chromium.launch.return_value.close.assert_called_once()


def test_shared_state_excludes_other_sites_and_similar_domains():
    domains = ['yjs1.ustc.edu.cn', 'id.ustc.edu.cn', 'passport.ustc.edu.cn', '.ustc.edu.cn',
               'mail.example', '.ustc.edu.cn.attacker.example']
    origins = ['https://id.ustc.edu.cn', 'https://yjs1.ustc.edu.cn',
               'https://mail.example', 'http://id.ustc.edu.cn', 'https://id.ustc.edu.cn.attacker.example']
    state = {'cookies': [{'domain': domain, 'name': 'fixture'} for domain in domains],
             'origins': [{'origin': origin, 'localStorage': [{'name': 'fixture', 'value': 'offline'}]} for origin in origins]}
    saved = school_state(state)
    assert [cookie['domain'] for cookie in saved['cookies']] == domains[:4]
    assert [origin['origin'] for origin in saved['origins']] == origins[:2]
    assert len(state['cookies']) == 6

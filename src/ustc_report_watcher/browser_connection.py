"""Attach to the user's Edge without creating another profile or closing it."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
import os
import re
from inspect import signature

from .auth import AuthExpired, open_login_page


AUTH_HOSTS = frozenset(('yjs1.ustc.edu.cn', 'passport.ustc.edu.cn', 'id.ustc.edu.cn'))


def edge_endpoint(value='auto'):
    if value == 'auto':
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            raise AuthExpired('无法定位当前 Edge 的用户目录，请指定本机调试端点。')
        port_file = Path(local) / 'Microsoft/Edge/User Data/DevToolsActivePort'
        try:
            lines = port_file.read_text(encoding='utf-8').splitlines()
            port = int(lines[0])
            if not 1 <= port <= 65535:
                raise ValueError
            path = lines[1]
            if not re.fullmatch(r'/devtools/browser/[A-Za-z0-9-]+', path):
                raise ValueError
        except (OSError, ValueError, IndexError):
            raise AuthExpired('当前 Edge 尚未开放调试连接。请在日常 Edge 打开 edge://inspect/#remote-debugging，允许此浏览器实例的远程调试后重试；无需重启浏览器。') from None
        return f'ws://127.0.0.1:{port}{path}'
    try:
        parts = urlsplit(value)
        valid = (parts.scheme in ('http', 'ws') and parts.hostname in ('127.0.0.1', 'localhost', '::1')
                 and parts.port is not None and 1 <= parts.port <= 65535 and not parts.username and not parts.password
                 and not parts.query and not parts.fragment)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError('浏览器调试端点必须为带端口的本机 http/ws 地址，或 auto。')
    return value


def school_state(state):
    """Export only school authentication, never other websites' login state."""
    cookies = [cookie for cookie in state.get('cookies', [])
               if cookie.get('domain', '').lstrip('.').lower() in AUTH_HOSTS | {'ustc.edu.cn'}]
    origins = [origin for origin in state.get('origins', [])
               if urlsplit(origin.get('origin', '')).scheme == 'https'
               and urlsplit(origin.get('origin', '')).hostname in AUTH_HOSTS]
    return {'cookies': cookies, 'origins': origins}


@dataclass
class LoginConnection:
    browser: object
    context: object
    page: object
    shared: bool


@contextmanager
def login_connection(playwright, config, capture, fresh=False, endpoint=None):
    settings = config['browser']
    shared = (settings['login_mode'] == 'existing' or endpoint is not None) and not fresh
    if fresh and endpoint is not None:
        raise ValueError('--fresh 与 --cdp-endpoint 不能同时使用。')
    if shared:
        target = edge_endpoint(endpoint or settings['cdp_endpoint'])
        try:
            connect = playwright.chromium.connect_over_cdp
            options = {'timeout': 45000}
            if 'no_defaults' in signature(connect).parameters:
                options['no_defaults'] = True
            browser = connect(target, **options)
        except Exception:
            raise AuthExpired('无法连接当前 Edge。请确认它已允许远程调试，并在浏览器出现连接确认时允许本次连接；程序没有启动其他浏览器。') from None
        if not browser.contexts:
            raise AuthExpired('已连接浏览器，但未找到默认浏览器会话。')
        context = browser.contexts[0]
        context.on('response', capture)
        try:
            # A separate task tab shares the real default context, including SSO.
            page = context.new_page()
            from .auth import PORTAL
            page.goto(PORTAL, wait_until='domcontentloaded', timeout=60000)
            page.bring_to_front()
            yield LoginConnection(browser, context, page, True)
        finally:
            context.remove_listener('response', capture)
            # Never close a borrowed browser or its default context. Playwright's
            # enclosing driver lifetime disconnects this client when login ends.
    else:
        browser = playwright.chromium.launch(channel='msedge', headless=False)
        try:
            context, page = open_login_page(browser, config, capture, fresh=fresh)
            yield LoginConnection(browser, context, page, False)
        finally:
            browser.close()

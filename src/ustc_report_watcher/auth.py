import time
from pathlib import Path
from urllib.parse import urlsplit
from .security import save_secret, load_secret

PORTAL = "https://yjs1.ustc.edu.cn/gsapp/sys/yjsemaphome/portal/index.do?forceCas=1"


class AuthExpired(RuntimeError):
    pass


class StructureError(RuntimeError):
    pass


def school_url(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname == "yjs1.ustc.edu.cn"


def require_session(path):
    if not path.exists():
        raise AuthExpired("尚未登录，请运行 login 并进入学校学术报告列表。")
    return load_secret(path)


def api_session_state(original, current):
    """API requests rotate cookies but cannot update localStorage/IndexedDB."""
    from copy import deepcopy
    result = deepcopy(original)
    result['cookies'] = current['cookies']
    return result


def recover_session(playwright, config, state):
    """One bounded, ordinary SSO navigation; never fill or submit authentication forms."""
    browser = playwright.chromium.launch(channel='msedge', headless=True)
    try:
        context = browser.new_context(storage_state=state)

        def restrict(route):
            parts = urlsplit(route.request.url)
            if parts.scheme == 'https' and parts.hostname in ('yjs1.ustc.edu.cn', 'passport.ustc.edu.cn', 'id.ustc.edu.cn') and not parts.username:
                route.continue_()
            else:
                route.abort()

        context.route('**/*', restrict)
        page = context.new_page()
        timeout = min(config['fetch']['request_timeout_seconds'], 30) * 1000
        try:
            response = page.goto(PORTAL, wait_until='domcontentloaded', timeout=timeout)
            if response and response.status >= 400:
                raise AuthExpired('学校入口拒绝当前会话。')
            page.wait_for_url(lambda url: school_url(url), wait_until='domcontentloaded', timeout=timeout)
        except Exception:
            raise AuthExpired('自动续接未完成；学校统一认证可能已过期或当前网络不可用，请检查网络后重试或运行 login。') from None
        if not school_url(page.url):
            raise AuthExpired('学校统一认证已过期，请运行 login 自行重新登录。')
        # The caller must validate report data before saving this candidate state.
        return context.storage_state(indexed_db=True)
    finally:
        browser.close()


def open_login_page(browser, config, capture, fresh=False):
    """Retry a redirect loop once without importing the saved browser state."""
    saved = config.path('auth_state')
    attempts = (True, False) if saved.exists() and not fresh else (False,)
    for reuse in attempts:
        context = browser.new_context(storage_state=require_session(saved)) if reuse else browser.new_context()
        try:
            context.on('response', capture)
            page = context.new_page()
            page.goto(PORTAL, wait_until='domcontentloaded', timeout=60000)
            return context, page
        except Exception as error:
            context.close()
            if 'net::ERR_TOO_MANY_REDIRECTS' not in str(error):
                raise
            if not reuse:
                raise AuthExpired('全新会话仍出现重定向循环，请稍后重试或检查学校统一认证服务。') from None


def login(config, timeout_seconds=900, fresh=False, cdp_endpoint=None):
    """Use an isolated Edge or attach to the user's explicitly configured Edge."""
    from playwright.sync_api import sync_playwright
    captures = []
    with sync_playwright() as p:
        def capture(response):
            if not school_url(response.url) or '/sys/xsbgglappustc/modules/' not in response.url or response.request.resource_type not in ("xhr", "fetch"):
                return
            if "json" not in response.headers.get("content-type", ""):
                return
            try:
                body = response.json()
                if len(str(body)) < 5_000_000 and len(captures) < 300:
                    request = response.request
                    captures.append({"url": response.url, "method": request.method,
                                     "body": request.post_data, "json": body})
            except Exception:
                pass  # Non-JSON browser responses are not report candidates.

        from .browser_connection import login_connection
        with login_connection(p, config, capture, fresh, cdp_endpoint) as connection:
            return finish_login(config, connection, captures, timeout_seconds)


def finish_login(config, connection, captures, timeout_seconds):
    import tkinter as tk
    from tkinter import messagebox
    from .browser_connection import school_state
    context, page = connection.context, connection.page
    panel = tk.Tk()
    panel.title("USTC Report Watcher · 保存登录")
    panel.geometry("520x220")
    location = '当前 Edge 的新标签页' if connection.shared else '新开的 Edge 窗口'
    tk.Label(panel, text=f"请在{location}中登录。\n进入学术报告列表，翻一次页并打开一条详情，\n然后点击下面的保存按钮。\n账号密码不会保存；会话使用当前用户 DPAPI 加密。", padx=15, pady=15).pack()
    done = {"save": False, "closed": False}

    def finish():
        pages = [item for item in context.pages if school_url(item.url)]
        if not pages:
            messagebox.showerror("尚未完成", "请先完成学校登录并进入研究生系统。")
            return
        done["save"] = True

    tk.Button(panel, text="保存登录态和接口调查，完成", command=finish).pack(pady=6)
    panel.protocol("WM_DELETE_WINDOW", lambda: done.update(closed=True))
    deadline = time.monotonic() + timeout_seconds
    try:
        while not done["save"] and not done["closed"] and time.monotonic() < deadline:
            panel.update()
            page.wait_for_timeout(150)
        if not done["save"]:
            raise AuthExpired("登录未保存，可再次运行 login。")
        saved_state = context.storage_state(indexed_db=True)
        save_secret(config.path("auth_state"), school_state(saved_state) if connection.shared else saved_state)
        for item in captures:
            if isinstance(item['json'], dict) and 'models' in item['json']:
                item['json']['models'] = [model for model in item['json']['models'] if model.get('name') == 'wxbgbgdz']
        save_secret(config.root / ".auth/discovery.bin", captures)
        # Save only actual observed URLs, including the current list page.
        save_secret(config.root / ".auth/pages.bin", [item.url for item in context.pages if school_url(item.url)])
        from .discovery import configure_verified_source
        configure_verified_source(config, captures)
    finally:
        panel.destroy()
    return len(captures)

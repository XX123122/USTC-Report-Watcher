from types import SimpleNamespace
from unittest.mock import Mock

from ustc_report_watcher.tray import TrayController


def controller(started=True):
    root, check, error, icon = Mock(), Mock(), Mock(), Mock()
    icon.start.return_value = started
    factory = Mock(return_value=icon)
    tray = TrayController(root, check, error, factory=factory)
    return tray, root, check, error, icon, factory


def test_close_hides_window_and_creates_only_one_tray_icon():
    tray, root, check, error, icon, factory = controller()
    close = root.protocol.call_args.args[1]
    close()
    close()
    assert root.protocol.call_args.args[0] == 'WM_DELETE_WINDOW'
    assert root.withdraw.call_count == 2
    root.destroy.assert_not_called()
    factory.assert_called_once_with(tray.actions)
    icon.start.assert_called_once()
    check.assert_not_called()
    error.assert_not_called()


def test_tray_menu_actions_are_dispatched_by_tk_poll():
    tray, root, check, error, icon, factory = controller()
    tray.hide()
    tray.actions.put('show')
    tray.actions.put('check')
    root.deiconify.assert_not_called()
    check.assert_not_called()
    assert tray.poll()
    root.deiconify.assert_called_once()
    root.lift.assert_called_once()
    check.assert_called_once()
    tray.actions.put('quit')
    assert not tray.poll()
    icon.stop.assert_called_once()
    root.destroy.assert_called_once()
    tray.shutdown()
    root.destroy.assert_called_once()


def test_failed_tray_creation_keeps_window_reachable():
    tray, root, check, error, icon, factory = controller(started=False)
    tray.hide()
    root.withdraw.assert_not_called()
    root.deiconify.assert_called_once()
    root.destroy.assert_not_called()
    error.assert_called_once()
    assert tray.tray is None
    tray.shutdown()
    root.destroy.assert_called_once()


def test_destroyed_window_removes_tray_icon():
    tray, root, check, error, icon, factory = controller()
    tray.hide()
    tray._destroyed(SimpleNamespace(widget=object()))
    icon.stop.assert_not_called()
    tray._destroyed(SimpleNamespace(widget=root))
    icon.stop.assert_called_once()
    assert not tray.poll()


def test_viewer_close_restore_and_quit_integration(config, monkeypatch):
    import time
    from ustc_report_watcher.viewer import build_window

    icons = []
    class FakeTray:
        def __init__(self, actions):
            self.actions = actions
            self.stopped = False
            icons.append(self)
        def start(self):
            return True
        def stop(self):
            self.stopped = True

    def create(root, check, on_error):
        return TrayController(root, check, on_error, factory=FakeTray)

    monkeypatch.setattr('ustc_report_watcher.viewer.TrayController', create)
    root = build_window(config, hidden=True)
    destroyed = False
    try:
        root.update()
        root.tk.call(root.protocol('WM_DELETE_WINDOW'))
        assert root.winfo_exists()
        assert root.state() == 'withdrawn'
        assert len(icons) == 1
        icons[0].actions.put('show')
        deadline = time.monotonic() + 2
        while root.state() == 'withdrawn' and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert root.state() == 'normal'
        icons[0].actions.put('quit')
        while not icons[0].stopped and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert icons[0].stopped
        destroyed = True
    finally:
        if not destroyed:
            for callback in root.tk.call('after', 'info'):
                root.after_cancel(callback)
            root.destroy()

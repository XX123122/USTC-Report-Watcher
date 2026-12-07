"""Windows notification-area icon; all Tk work stays on the Tk thread."""
import queue
import threading


class SystemTray:
    def __init__(self, actions):
        self.actions = actions
        self.icon = None
        self.thread = None
        self.ready = threading.Event()
        self.failed = False

    def start(self):
        import pystray
        from PIL import Image, ImageDraw
        image = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((1, 1, 62, 62), radius=14, fill='#2563eb')
        draw.line((18, 17, 18, 37), fill='white', width=7)
        draw.line((46, 17, 46, 37), fill='white', width=7)
        draw.arc((18, 23, 46, 51), 0, 180, fill='white', width=7)
        self.icon = pystray.Icon('USTCReportWatcher', image, '中科大学术报告监控', pystray.Menu(
            pystray.MenuItem('显示窗口', lambda icon, item: self.actions.put('show'), default=True),
            pystray.MenuItem('立即检查', lambda icon, item: self.actions.put('check')),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem('退出程序', lambda icon, item: self.actions.put('quit')),
        ))
        self.thread = threading.Thread(target=self._run, name='watcher-tray', daemon=True)
        self.thread.start()
        if not self.ready.wait(3) or self.failed:
            self.stop()
            return False
        return True

    def _run(self):
        def setup(icon):
            try:
                icon.visible = True
            except Exception:
                self.failed = True
            finally:
                self.ready.set()
        try:
            self.icon.run(setup=setup)
        except Exception:
            self.failed = True
            self.ready.set()

    def stop(self):
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.thread and self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(timeout=1)


class TrayController:
    def __init__(self, root, check, on_error, factory=SystemTray):
        self.root, self.check, self.on_error, self.factory = root, check, on_error, factory
        self.actions = queue.Queue()
        self.tray = None
        self.closed = False
        root.protocol('WM_DELETE_WINDOW', self.hide)
        root.bind('<Destroy>', self._destroyed, add='+')

    def hide(self):
        if self.closed:
            return
        if self.tray is None:
            candidate = None
            try:
                candidate = self.factory(self.actions)
                if not candidate.start():
                    raise RuntimeError('Tray unavailable')
                self.tray = candidate
            except Exception:
                if candidate:
                    candidate.stop()
                self.root.deiconify()
                self.on_error('无法创建系统托盘图标，窗口将保持打开。可使用“退出程序”结束查看器。')
                return
        self.root.withdraw()

    def restore(self):
        if not self.closed:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()

    def poll(self):
        while not self.closed:
            try:
                action = self.actions.get_nowait()
            except queue.Empty:
                break
            if action == 'show':
                self.restore()
            elif action == 'check':
                self.check()
            elif action == 'quit':
                self.shutdown()
        return not self.closed

    def shutdown(self):
        if not self.closed:
            self.closed = True
            self._stop()
            self.root.destroy()

    def _stop(self):
        if self.tray:
            self.tray.stop()
            self.tray = None

    def _destroyed(self, event):
        if event.widget is self.root:
            self.closed = True
            self._stop()

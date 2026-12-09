"""Browser startup regression tests; no real browser or package installation."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch, call

from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtWidgets import QApplication
from pomera import browser_launch as launch, browser_setup as setup

URL = 'https://fixture.example.test/connect?port=32100&state=' + 'a' * 64


class BrowserLaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def launcher(self):
        result = launch.BrowserLauncher(platform='linux')
        self.addCleanup(result.cancel)
        return result

    def test_detect_graphical_browser_and_skip_broken_or_duplicate_aliases(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            firefox = root / 'firefox-esr'; firefox.write_text('fixture')
            alias = root / 'firefox'; alias.symlink_to(firefox)
            chromium = root / 'chromium'; chromium.write_text('fixture')
            programs = {'firefox-esr':str(firefox),'firefox':str(alias),'chromium':str(chromium)}
            with patch.object(launch.shutil,'which',side_effect=programs.get):
                self.assertEqual(launch.installed_browsers(),[str(firefox),str(chromium)])
        self.assertNotIn('www-browser',launch.BROWSERS)
        self.assertNotIn('x-www-browser',launch.BROWSERS)

    def test_missing_browser_fails_before_using_desktop_launcher(self):
        browser=self.launcher()
        with patch.object(launch,'installed_browsers',return_value=[]), \
             patch.object(launch.QDesktopServices,'openUrl') as desktop, \
             patch.object(launch.subprocess,'Popen') as popen:
            self.assertFalse(browser.open(URL))
            self.assertEqual(browser.error,'browser_missing')
            desktop.assert_not_called(); popen.assert_not_called()
            self.assertFalse(browser.timer.isActive())

    def test_launch_passes_single_url_argument_without_shell_and_detaches_browser(self):
        browser=self.launcher(); process=Mock(); process.poll.return_value=None
        with patch.object(launch,'installed_browsers',return_value=['/usr/bin/firefox-esr']), \
             patch.object(launch.subprocess,'Popen',return_value=process) as popen:
            self.assertTrue(browser.open(URL))
            args,kwargs=popen.call_args
            self.assertEqual(args[0],['/usr/bin/firefox-esr',URL])
            self.assertNotIn('shell',kwargs)
            self.assertTrue(kwargs['start_new_session'])
            self.assertEqual(kwargs['stderr'],subprocess.DEVNULL)
        with patch.object(launch,'_reap') as reap:
            browser.cancel()
            reap.assert_called_once_with(process)
        process.kill.assert_not_called(); process.terminate.assert_not_called()

    def test_async_failure_retries_next_browser_and_reports_if_all_fail(self):
        browser=self.launcher(); failures=[]; browser.failed.connect(failures.append)
        first=Mock(); first.poll.return_value=1
        second=Mock(); second.poll.return_value=2
        with patch.object(launch,'installed_browsers',return_value=['/firefox','/chromium']), \
             patch.object(launch.subprocess,'Popen',side_effect=[first,second]) as popen:
            self.assertTrue(browser.open(URL))
            browser.check(); self.assertEqual(popen.call_count,2)
            self.assertEqual(popen.call_args.args[0],['/chromium',URL])
            self.assertEqual(failures,[])
            browser.check(); self.assertEqual(failures,['browser_failed'])
            self.assertFalse(browser.timer.isActive())

    def test_os_launch_error_retries_and_successful_forwarding_is_not_failure(self):
        browser=self.launcher(); failures=[]; browser.failed.connect(failures.append)
        process=Mock(); process.poll.return_value=0
        with patch.object(launch,'installed_browsers',return_value=['/missing','/firefox']), \
             patch.object(launch.subprocess,'Popen',side_effect=[FileNotFoundError(),process]):
            self.assertTrue(browser.open(URL))
            browser.check()
            self.assertEqual(failures,[])
            self.assertFalse(browser.timer.isActive())

    def test_watch_period_is_bounded_and_cancel_does_not_open_another_browser(self):
        browser=self.launcher(); process=Mock(); process.poll.return_value=None
        with patch.object(launch,'installed_browsers',return_value=['/firefox','/chromium']), \
             patch.object(launch.subprocess,'Popen',return_value=process) as popen, \
             patch.object(launch.time,'monotonic',return_value=100) as clock, \
             patch.object(launch,'_reap') as reap:
            browser.open(URL); clock.return_value=111; browser.check()
            self.assertFalse(browser.timer.isActive())
            self.assertIsNone(browser.url)
            reap.assert_called_with(process)
            process.poll.return_value=1; browser.check()
            self.assertEqual(popen.call_count,1)

    def test_real_failing_process_reaches_failure_via_qt_event_loop(self):
        browser=self.launcher(); loop=QEventLoop(); errors=[]
        browser.failed.connect(lambda message:(errors.append(message),loop.quit()))
        # /bin/false simulates an installed wrapper whose browser cannot start.
        with patch.object(launch,'installed_browsers',return_value=['/bin/false']):
            self.assertTrue(browser.open(URL))
            QTimer.singleShot(1500,loop.quit); loop.exec_()
        self.assertEqual(errors,['browser_failed'])
        self.assertIsNone(browser.process)

    def test_unsafe_urls_never_spawn_process(self):
        browser=self.launcher()
        with patch.object(launch.subprocess,'Popen') as popen:
            for url in ['file:///etc/passwd','javascript:alert(1)','--bad','http://fixture.test',
                        'https://user:pass@fixture.test','https://fixture.test\n']:
                self.assertFalse(browser.open(url))
            popen.assert_not_called()


class BrowserSetupTests(unittest.TestCase):
    def test_installer_only_runs_fixed_apt_commands_with_interactive_confirmation(self):
        with patch.object(setup,'is_debian',return_value=True), \
             patch.object(setup.shutil,'which',side_effect=lambda name:'/usr/bin/'+name), \
             patch.object(setup.subprocess,'run') as run, patch('builtins.print'):
            self.assertEqual(setup.main(),0)
            self.assertEqual(run.call_args_list,[call(['sudo','apt-get','update'],check=True),
                call(['sudo','apt-get','--no-remove','install','firefox-esr'],check=True)])

    def test_unsupported_or_failed_install_never_claims_completion(self):
        with patch.object(setup,'is_debian',return_value=False), \
             patch.object(setup.subprocess,'run') as run, patch('builtins.print') as output:
            self.assertEqual(setup.main(),1); run.assert_not_called()
        with patch.object(setup,'is_debian',return_value=True), \
             patch.object(setup.shutil,'which',return_value='/usr/bin/fixture'), \
             patch.object(setup.subprocess,'run',side_effect=subprocess.CalledProcessError(100,'fixture')) as run, \
             patch('builtins.print') as output:
            self.assertEqual(setup.main(),1)
            self.assertEqual(run.call_count,1)
            self.assertIn('完了していません',output.call_args.args[0])


if __name__ == '__main__': unittest.main()

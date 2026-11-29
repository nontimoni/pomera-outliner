"""Mixed document tabs and file transitions using actual compatible canvas stores."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    import yaml
    from PyQt5.QtWidgets import QApplication
    from pomera.app import MainWindow
    from pomera.canvas_storage import CanvasStore
    from pomera.session import WorkspaceSession
    AVAILABLE = True
except ImportError:
    AVAILABLE = False
from pomera.model import Outline
from pomera.storage import AtomicStore

@unittest.skipUnless(AVAILABLE, 'Qt and PyYAML required')
class MixedCanvasTabs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.folder=Path(self.tmp.name)
        outline=Outline()
        outline.set_text(outline.selected_id, 'アウトラインは保持')
        outline.appearance={'font_size':22,'writing_mode':'vertical'}
        store=AtomicStore(self.folder/'outline.json');store.save(outline)
        self.window=MainWindow(outline,store)
        self.window.show();self.app.processEvents()
        self.errors=patch('pomera.app.QMessageBox.critical').start()
        self.addCleanup(patch.stopall)

    def tearDown(self):
        self.window.close();self.window.deleteLater();self.app.processEvents()
        self.tmp.cleanup()

    def create_canvas(self):
        self.assertTrue(self.window.new_document(kind='thinkdraw'))
        doc=self.window.outline
        a=doc.create_text('最初のアイデア',100,90)
        b=doc.create_text('つながる考え',390,90)
        doc.connect(a,b,'arrow')
        self.window.view.rebuild();self.window.changed()
        self.app.processEvents()
        return doc,a,b

    def test_canvas_and_outline_remain_independent(self):
        original=self.window.outline
        doc,a,b=self.create_canvas()
        self.assertEqual(self.window.tabs.count(),2)
        self.assertFalse(self.window.writing_button.isEnabled())
        self.window.set_font_size(30)
        self.window.tabs.setCurrentIndex(0);self.app.processEvents()
        self.assertIs(self.window.outline,original)
        self.assertEqual((self.window.font_size,self.window.writing_mode),(22,'vertical'))
        self.window.tabs.setCurrentIndex(1);self.app.processEvents()
        self.assertIs(self.window.outline,doc)
        self.assertEqual(self.window.font_size,30)
        self.assertEqual(doc.nodes[a]['links'][0]['to'],b)
        self.assertTrue(self.window.save())
        self.assertEqual(CanvasStore(self.window.store.path).load().nodes[a]['title'],'最初のアイデア')

    def test_canvas_save_as_archives_then_blanks_only_current_tab(self):
        doc,a,b=self.create_canvas()
        target=self.folder/'完成.thinkdraw'
        with patch('pomera.app.QFileDialog.getSaveFileName',return_value=(str(target),'')):
            self.assertTrue(self.window.save_as())
        self.assertEqual(len(self.window.outline.nodes),1)
        archived=CanvasStore(target/'root.md').load()
        self.assertEqual(archived.nodes[a]['links'][0]['to'],b)
        self.assertEqual(self.window.tabs.count(),2)
        self.window.tabs.setCurrentIndex(0);self.app.processEvents()
        self.assertEqual(self.window.outline.nodes[self.window.outline.roots[0]].text,'アウトラインは保持')
        self.assertTrue(self.window.open_path(target))
        self.assertEqual(self.window.outline.nodes[a]['title'],'最初のアイデア')

    def test_mixed_tabs_resume_with_canvas_active(self):
        doc,a,b=self.create_canvas()
        self.assertTrue(self.window.save())
        self.window.close();self.window.deleteLater();self.app.processEvents()
        workspace=WorkspaceSession.restore(self.folder)
        i=workspace.active_index;session=workspace.sessions[i]
        self.window=MainWindow(workspace.outlines[i],session.store,session=session,workspace=workspace)
        self.window.show();self.app.processEvents()
        self.assertTrue(self.window.is_canvas())
        self.assertEqual(self.window.tabs.count(),2)
        self.assertEqual(self.window.outline.nodes[a]['title'],'最初のアイデア')
        self.window.tabs.setCurrentIndex(0);self.app.processEvents()
        self.assertEqual(self.window.writing_mode,'vertical')
        self.assertTrue(self.window.writing_button.isEnabled())

if __name__=='__main__': unittest.main()

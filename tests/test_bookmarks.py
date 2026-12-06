"""Bookmarks persist separately from editable collection copies."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from pomera.bookmarks import BookmarkIndex, append_bookmarks, new_collection
from pomera.model import Outline
from pomera.storage import AtomicStore

APPEARANCE={'font_size':14,'writing_mode':'vertical','wrap_lines':False}

class BookmarkTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.index=BookmarkIndex(self.root)
        self.doc=Outline();self.first=self.doc.selected_id;self.doc.nodes[self.first].text='First'
        self.path=self.root/'original.json'

    def add(self,text='Second',path=None):
        node_id=self.doc.add_after(self.doc.selected_id,text)
        self.index.toggle(path or self.path,self.doc.nodes[node_id])
        return node_id

    def test_global_newest_order_and_toggle_survive_restart(self):
        when=datetime(2026,12,6,tzinfo=timezone.utc)
        self.index.toggle(self.path,self.doc.nodes[self.first],now=when)
        second=self.add(path=self.root/'another.json')
        loaded=BookmarkIndex(self.root)
        self.assertEqual([i['text'] for i in loaded.newest()],['Second','First'])
        self.assertEqual(loaded.ids_for(self.path),{self.first})
        self.assertEqual(loaded.ids_for(self.root/'another.json'),{second})
        loaded.toggle(self.path,self.doc.nodes[self.first])
        self.assertEqual(len(BookmarkIndex(self.root).newest()),1)

    def test_save_failure_leaves_original_index_and_memory(self):
        self.index.toggle(self.path,self.doc.nodes[self.first])
        before=self.index.path.read_bytes()
        with patch.object(AtomicStore,'_replace_bytes',side_effect=OSError('full')):
            with self.assertRaises(OSError):self.index.toggle(self.path,self.doc.nodes[self.first])
        self.assertEqual(self.index.path.read_bytes(),before)
        self.assertEqual(len(self.index.newest()),1)

    def test_collection_oldest_first_new_ids_and_independent_edits(self):
        self.index.toggle(self.path,self.doc.nodes[self.first]);self.add()
        collection=new_collection(self.index.data['items'],APPEARANCE)
        self.assertEqual([collection.nodes[i].text for i in collection.roots],['First','Second'])
        self.assertTrue(set(collection.nodes).isdisjoint(self.doc.nodes))
        collection.set_text(collection.roots[0],'EDITED COPY')
        copied_ids=list(collection.bookmark_export['copied_ids'])
        collection.delete(collection.roots[1])
        self.add('Third')
        staged=append_bookmarks(collection,self.index.data['items'])
        self.assertEqual([staged.nodes[i].text for i in staged.roots],['EDITED COPY','Third'])
        self.assertEqual(collection.bookmark_export['copied_ids'],copied_ids)
        self.assertEqual([i['text'] for i in self.index.newest()],['Third','Second','First'])
        self.assertIsNone(append_bookmarks(staged,self.index.data['items']))

    def test_source_edits_update_list_but_do_not_rewrite_existing_copy(self):
        self.index.toggle(self.path,self.doc.nodes[self.first])
        collection=new_collection(self.index.data['items'],APPEARANCE)
        self.doc.set_text(self.first,'New source');self.index.refresh_source(self.path,self.doc)
        self.assertEqual(self.index.newest()[0]['text'],'New source')
        self.assertIsNone(append_bookmarks(collection,self.index.data['items']))
        self.assertEqual(collection.nodes[collection.roots[0]].text,'First')

    def test_removed_bookmark_keeps_copy_and_readded_bookmark_appends_once(self):
        self.index.toggle(self.path,self.doc.nodes[self.first])
        collection=new_collection(self.index.data['items'],APPEARANCE)
        self.index.toggle(self.path,self.doc.nodes[self.first])
        self.assertIsNone(append_bookmarks(collection,self.index.data['items']))
        self.index.toggle(self.path,self.doc.nodes[self.first])
        collection=append_bookmarks(collection,self.index.data['items'])
        self.assertEqual(len(collection.roots),2)
        self.assertIsNone(append_bookmarks(collection,self.index.data['items']))

    def test_metadata_survives_serialization_and_undo_does_not_recopy(self):
        self.index.toggle(self.path,self.doc.nodes[self.first])
        collection=new_collection(self.index.data['items'],APPEARANCE)
        collection.set_text(collection.selected_id,'Edited')
        copy=Outline.from_dict(json.loads(json.dumps(collection.to_dict())))
        self.assertEqual(copy.bookmark_export,collection.bookmark_export)
        collection.undo()
        self.assertIsNone(append_bookmarks(collection,self.index.data['items']))
        collection.delete(collection.selected_id)
        self.assertIsNone(append_bookmarks(collection,self.index.data['items']))

    def test_empty_collection_preserves_user_text_and_appends_to_tail(self):
        collection=new_collection([],APPEARANCE)
        collection.set_text(collection.selected_id,'My own writing')
        self.index.toggle(self.path,self.doc.nodes[self.first])
        staged=append_bookmarks(collection,self.index.data['items'])
        self.assertEqual([staged.nodes[i].text for i in staged.roots],['My own writing','First'])

    def test_rename_tracks_source_and_export_paths(self):
        self.index.toggle(self.path,self.doc.nodes[self.first]);self.index.register_export(self.path,'fixture-export')
        target=self.root/'renamed.json';self.index.relocate(self.path,target)
        self.assertEqual(self.index.ids_for(self.path),set())
        self.assertEqual(self.index.ids_for(target),{self.first})
        self.assertEqual(self.index.data['exports'][0]['path'],str(target))

    def test_invalid_metadata_and_index_are_rejected_without_overwrite(self):
        data=self.doc.to_dict();data['bookmark_export']={'version':1,'id':'x','copied_ids':['same','same']}
        with self.assertRaises(ValueError):Outline.from_dict(data)
        self.index.path.write_text('{broken')
        with self.assertRaises(ValueError):BookmarkIndex(self.root)
        self.assertEqual(self.index.path.read_text(),'{broken')

if __name__=='__main__':unittest.main()

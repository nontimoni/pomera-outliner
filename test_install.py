from pathlib import Path
import hashlib
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
import install as i

class Staging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, 'argv', [str(Path(__file__).with_name("dm.pyz"))]):
            cls.payload=i.verified_payload()

    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p=Path(d.name)
        self.fd=os.open(d.name,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.fd)
    def put(self,data=None):
        return i.stage(self.fd,self.payload if data is None else data)
    def test_create_verify_repeat(self):
        f=self.p/i.TARGET
        self.assertTrue(self.put())
        ino=f.stat().st_ino
        self.assertFalse(self.put())
        self.assertEqual(f.stat().st_ino,ino)
        self.assertEqual(hashlib.sha256(f.read_bytes()).hexdigest(),i.EXPECTED)
    def test_wrong_existing_case(self):
        f=self.p/i.TARGET.lower()
        f.write_bytes(b'preexisting')
        with self.assertRaises(i.Stop):self.put()
        self.assertEqual(f.read_bytes(),b'preexisting')
    def test_symlink(self):
        target=self.p/'mine'
        target.write_bytes(b'private')
        (self.p/i.TARGET).symlink_to(target)
        with self.assertRaises(OSError):self.put()
        self.assertEqual(target.read_bytes(),b'private')
    def test_reject_payload(self):
        with self.assertRaises(i.Stop):self.put(b'bad')
        self.assertEqual(list(self.p.iterdir()),[])
    def test_io_error_cleanup(self):
        with patch.object(i.os,'fsync',side_effect=OSError("test")):
            with self.assertRaises(OSError):self.put()
        self.assertEqual(list(self.p.iterdir()),[])
    def test_mount(self):
        root='123 11 179:10 / / rw - ext4 /dev/mmcblk1p2 rw'.split()
        part='124 123 179:9 / /mnt/sd rw,sync - vfat /dev/mmcblk1p1 rw'.split()
        check=lambda rows:i.inspect(rows,'179:10','179:9')
        self.assertEqual(check([root,part]),'124')
        self.assertIsNone(check([root]))
        for key,bad in [(2,'179:1'),(3,'/subdir'),(4,'/media/sd'),(5,'ro'),(7,'ext4')]:
            other=part.copy()
            other[key]=bad
            with self.assertRaises(i.Stop):check([root,other])
        with self.assertRaises(i.Stop):check([root,part,part])
        with self.assertRaises(i.Stop):check([part])
    def test_live_root(self):
        with patch('sys.argv',[str(Path(__file__).with_name('dm.pyz'))]),patch.object(i.os,'geteuid',return_value=0):
            with self.assertRaises(i.Stop):i.main()
    def test_race(self):
        validate=i.validate_file
        def collision(fd,name):
            validate(fd,name)
            (self.p/i.TARGET).write_bytes(b'keep')
        with patch.object(i,'validate_file',side_effect=collision):
            with self.assertRaises(FileExistsError):self.put()
        self.assertEqual((self.p/i.TARGET).read_bytes(),b'keep')
        self.assertEqual(len(list(self.p.iterdir())),1)
if __name__=='__main__': unittest.main()

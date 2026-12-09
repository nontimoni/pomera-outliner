"""Synthetic logs only; no real secrets, networking, keyboard, or suspend."""
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from pomera import wake_upload as up, wake_diagnostics as wake

CONFIG = {'format':'pomera-diagnostics-v1', 'site_url':'https://fixture.example.test',
          'site_token':'fixture-private-platform-token', 'upload_token':'a'*64, 'enabled':True}
NAME = 'incident-20261206-190000-fixture.jsonl'
CONTENT = (json.dumps({'event':'observation_marker','utc':'2026-12-06T10:00:00Z','fixture':True})+'\n').encode()


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def connect(self):
        up.write_json(self.root / 'sharing.json', CONFIG)

    def incident(self, name=NAME):
        path = self.root / name
        path.write_bytes(CONTENT)
        path.chmod(0o600)
        return path

    def test_connection_import_is_private_and_does_not_send(self):
        source = self.root / 'connection.json'
        source.write_text(json.dumps(CONFIG))
        with patch.object(up, 'send') as send:
            self.assertEqual(up.import_connection(source,self.root), CONFIG['site_url'])
            send.assert_not_called()
        self.assertEqual(stat.S_IMODE((self.root/'sharing.json').stat().st_mode),0o600)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode),0o700)
        self.assertEqual(up.load_config(self.root),CONFIG)
        up.set_enabled(False,self.root)
        self.assertFalse(up.load_config(self.root)['enabled'])

    def test_invalid_origins_tokens_and_world_readable_config_fail_closed(self):
        for url in ['http://example.test','https://user:pass@example.test','https://example.test/x',
                    'https://example.test?token=secret','https://example.test/#x','https://example.test:8443','https://exa\nmple.test']:
            with self.assertRaises(up.SharingError): up.validate_config(dict(CONFIG,site_url=url))
        with self.assertRaises(up.SharingError): up.validate_config(dict(CONFIG,site_token='x\r\ny'))
        self.connect()
        (self.root/'sharing.json').chmod(0o644)
        with self.assertRaises(up.SharingError): up.load_config(self.root)

    def test_nothing_queued_without_connection_and_symlinks_rejected(self):
        path=self.incident()
        self.assertFalse(up.enqueue(path))
        self.connect()
        link=self.root/'incident-20261206-190001-link.jsonl'
        link.symlink_to(path)
        with self.assertRaises(up.SharingError): up.enqueue(link)
        with self.assertRaises(OSError): up.read_bytes(link,up.MAX_BYTES)
        with self.assertRaises(up.SharingError): up.read_bytes(self.root,up.MAX_BYTES)

    def test_queue_survives_source_rotation_and_ack_removes_only_queue(self):
        self.connect()
        path=self.incident()
        up.enqueue(path)
        path.unlink()
        sent=[]
        def sender(config,name,content):
            sent.append((name,content)); return hashlib.sha256(content).hexdigest()
        up.upload_pending(self.root,sender=sender,now=100)
        self.assertEqual(sent,[(NAME,CONTENT)])
        self.assertEqual(up.queued(self.root),[])
        self.assertTrue((self.root/'sent'/(NAME+'.json')).exists())
        self.assertTrue(up.read_status(self.root)['last_success'])

    def test_offline_retry_backoff_and_eventual_success(self):
        self.connect(); path=self.incident(); up.enqueue(path)
        def offline(*_): raise up.SharingError('network_unavailable')
        up.upload_pending(self.root,sender=offline,now=100)
        self.assertEqual(len(up.queued(self.root)),1)
        self.assertEqual(up.read_status(self.root)['next_retry'],160)
        with patch.object(up,'send') as send:
            up.upload_pending(self.root,sender=send,now=120)
            send.assert_not_called()
        up.upload_pending(self.root,sender=lambda *args:hashlib.sha256(args[2]).hexdigest(),now=160)
        self.assertEqual(len(up.queued(self.root)),0)
        self.assertIsNone(up.read_status(self.root)['error'])

    def test_pause_preserves_queue_and_resume_uploads(self):
        self.connect(); up.enqueue(self.incident()); up.set_enabled(False,self.root)
        with patch.object(up,'send') as send:
            up.upload_pending(self.root,sender=send,now=100)
            send.assert_not_called()
        self.assertEqual(len(up.queued(self.root)),1)
        up.set_enabled(True,self.root)
        up.upload_pending(self.root,sender=lambda *args:hashlib.sha256(args[2]).hexdigest(),now=100)
        self.assertEqual(up.queued(self.root),[])

    def test_receipt_prevents_resending_after_crash_before_queue_unlink(self):
        self.connect(); path=self.incident(); up.enqueue(path)
        up.write_json(self.root/'sent'/(NAME+'.json'),{'sha256':hashlib.sha256(CONTENT).hexdigest()})
        with patch.object(up,'send') as send:
            up.upload_pending(self.root,sender=send,now=100)
            send.assert_not_called()
        self.assertTrue(up.enqueue(path))
        self.assertEqual(up.queued(self.root),[])

    def test_network_payload_has_only_incident_and_credentials_stay_in_headers(self):
        digest=hashlib.sha256(CONTENT).hexdigest()
        class Opener:
            def open(inner,request,timeout):
                self.assertEqual(request.full_url,CONFIG['site_url']+'/api/ingest')
                self.assertEqual(timeout,10)
                self.assertEqual(request.get_header('User-agent'),'PomeraWakeDiagnostics/1.0')
                payload=json.loads(request.data)
                self.assertEqual(set(payload),{'name','sha256','content'})
                self.assertNotIn(CONFIG['site_token'],request.data.decode())
                self.assertEqual(request.get_header('Oai-sites-authorization'),'Bearer '+CONFIG['site_token'])
                response=io.BytesIO(json.dumps({'ok':True,'sha256':digest}).encode()); response.status=200
                return response
        self.assertEqual(up.send(CONFIG,NAME,CONTENT,Opener()),digest)

    def test_wrong_ack_large_ack_and_http_errors_keep_files_and_hide_response(self):
        for body,code in [(b'{"ok":true,"sha256":"wrong"}',200),(b'x'*4097,200),(b'{}',201)]:
            class Opener:
                def open(self,*args,**kwargs):
                    response=io.BytesIO(body); response.status=code; return response
            with self.assertRaisesRegex(up.SharingError,'invalid_acknowledgement'):
                up.send(CONFIG,NAME,CONTENT,Opener())
        class Denied:
            def open(self,*args,**kwargs):
                raise HTTPError('https://example.test',403,'DO NOT LEAK',{},io.BytesIO(b'secret'))
        with self.assertRaisesRegex(up.SharingError,'^http_403$'):
            up.send(CONFIG,NAME,CONTENT,Denied())
        self.assertIsNone(up.NoRedirect().redirect_request(None,None,302,'',{},'https://other.test'))

    def test_no_empty_upload_or_repeated_status_write_and_backoff_is_respected(self):
        self.connect()
        recorder = wake.Recorder(self.root, automatic=True)
        self.addCleanup(recorder.close)
        with patch.object(up, 'write_json', wraps=up.write_json) as write:
            for _ in range(3):
                self.assertFalse(recorder.queue_closed())
            write.assert_not_called()
        self.incident()
        self.assertTrue(recorder.queue_closed())
        up.set_enabled(False, self.root)
        self.assertFalse(recorder.queue_closed())
        self.assertEqual(len(up.queued(self.root)), 1)
        up.set_enabled(True, self.root)
        up.write_json(self.root / 'sharing-status.json', {'next_retry': 200})
        with patch.object(up.time, 'time', return_value=190):
            self.assertFalse(recorder.queue_closed())
        with patch.object(up.time, 'time', return_value=200):
            self.assertTrue(recorder.queue_closed())
        self.assertTrue(up.retry_due({'next_retry': 99999}, 100))
        self.assertTrue(up.retry_due({'next_retry': 'unknown'}, 100))

    def test_recorder_never_queues_live_bundle_and_recovers_closed_files(self):
        self.connect()
        with patch.object(wake,'elapsed_clock',return_value=100) as clock:
            recorder=wake.Recorder(self.root,automatic=True)
            recorder.write('fixture',phase='before'); path=recorder.mark()
            recorder.queue_closed()
            self.assertEqual(up.queued(self.root),[])
            recorder.write('fixture',phase='after')
            clock.return_value=131
            recorder.write('fixture',phase='outside')
            self.assertEqual(len(up.queued(self.root)),1)
            data=up.queued(self.root)[0].read_text()
            self.assertIn('before',data); self.assertIn('after',data); self.assertNotIn('outside',data)
            recorder.close()
        # Restart also picks up a valid bundle left by a terminated process.
        recovered=self.incident('incident-20261206-190001-crash.jsonl')
        recorder=wake.Recorder(self.root,automatic=True); recorder.close()
        self.assertTrue(up.is_preserved(recovered))

    def test_queue_full_does_not_prune_unpreserved_observations(self):
        self.connect()
        with patch.object(up,'MAX_QUEUE_BYTES',1), patch.object(wake,'elapsed_clock',return_value=100) as clock:
            recorder=wake.Recorder(self.root,automatic=True)
            paths=[]
            for i in range(12):
                clock.return_value=100+i*31; paths.append(recorder.mark())
            recorder.close()
            self.assertTrue(all(p.exists() for p in paths))
            self.assertEqual(up.queued(self.root),[])
            self.assertEqual(up.read_json(self.root/'sharing-queue-status.json')['error'],'queue_full')

    def test_second_worker_cannot_send_while_first_holds_lock(self):
        import fcntl
        self.connect(); up.enqueue(self.incident())
        with (self.root/'.upload.lock').open('w') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with patch.object(up,'send') as send:
                up.upload_pending(self.root,sender=send,now=100)
                send.assert_not_called()


if __name__=='__main__': unittest.main()

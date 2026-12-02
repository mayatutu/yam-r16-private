import json
import multiprocessing
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import feishu_reporting as reporting
import yam_feishu_sender as sender
from store import Store


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.folder = self.root / 'eval-1'
        self.folder.mkdir()
        (self.folder / 'ui-origin.json').write_text(json.dumps({'feishu': {'enabled': True}}))
        self.db = self.root / 'db.sqlite'
        self.store = Store(self.db)
        self.store.register('eval-1', 'yam', 'tester')
        self.store.intent('eval-1', {'test': True})
        self.store.confirm('eval-1', {'test': True})
        self.station = SimpleNamespace(file=lambda key: self.db)
        self.response = {'url': 'https://example.invalid/bitable/v1/apps/app/tables/table/records',
                         'status': 200, 'body': {'code': 0, 'data': {'record': {'record_id': 'rec_mock'}}}}

    def receipt(self):
        return {**sender.record_confirmation([self.response]), 'verified_record': True}

    def projection(self, enabled=True):
        return reporting.apply_submission_status({'state': 'submitted', 'busy': False}, self.folder, True, enabled)

    def test_runtime_list_and_detail_share_gate(self):
        from runtime import Runtime
        runtime = Runtime.__new__(Runtime)
        runtime.store = self.store
        runtime.station = SimpleNamespace(data={'feishu_reporting_enabled': True})
        runtime.root = self.root
        manifest = self.folder / 'manifest.json'
        manifest.write_text('{}')
        runtime.original_summary = lambda _: {'id': 'eval-1', 'state': 'submitted', 'busy': False}
        runtime.original_detail = lambda eid: {**runtime.summary(manifest), 'runs': []}
        runtime.c = SimpleNamespace(rv=SimpleNamespace(load=lambda _: {}))
        self.assertEqual(runtime.summary(manifest)['state'], 'feishu_pending')
        self.assertEqual(runtime.detail('eval-1')['state'], 'feishu_pending')
        reporting.write(self.folder, {'status': 'sent', 'receipt': self.receipt()})
        self.assertEqual(runtime.detail('eval-1')['state'], 'submitted')
        reporting.write(self.folder, {'status': 'sent'})
        self.assertEqual(runtime.detail('eval-1')['state'], 'feishu_unknown')

    def test_router_confirmation_is_not_submission(self):
        self.assertEqual(self.store.get('eval-1')['state'], 'router_confirmed')
        self.assertEqual(self.projection()['state'], 'feishu_pending')
        self.assertTrue(self.projection()['busy'])
        self.assertEqual(self.projection(False)['state'], 'feishu_error')
        (self.folder / 'ui-origin.json').unlink()
        self.assertEqual(self.projection()['state'], 'feishu_error')

    def test_record_ack_rejects_business_http_missing_id_and_notification(self):
        for change in ({'body': {'code': 123, 'data': {'record_id': 'rec_mock'}}},
                       {'status': 500}, {'body': {'code': 0, 'data': {}}},
                       {'url': 'https://example.invalid/im/v1/messages'},
                       {'body': {'code': False, 'data': {'record_id': 'rec_mock'}}}):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                sender.record_confirmation([{**self.response, **change}])

    def test_record_ack_accepts_current_form_submit_path_and_nested_id(self):
        response = {
            'url': 'https://example.invalid/api/bitable/share/content',
            'status': 200,
            'body': {'code': 0, 'data': {'result': {'recordId': 'rec_current'}}},
        }
        self.assertEqual(sender.record_confirmation([response])['record_id'], 'rec_current')

    def test_reporter_success_is_durable_and_deduplicated(self):
        send = Mock(return_value=self.receipt())
        with patch.object(reporting, 'entry', return_value={}), patch.object(reporting, 'cleanup'):
            reporting.submit(self.station, self.folder, self.store.get('eval-1'), send)
            reporting.submit(self.station, self.folder, self.store.get('eval-1'), send)
        send.assert_called_once()
        self.assertEqual(self.projection()['state'], 'submitted')
        self.assertEqual(self.store.get('eval-1')['state'], 'submitted')

    def test_submission_finishes_while_export_holds_evaluation_lock(self):
        # Exercise real manifest/scene reads while another process owns export.
        (self.folder / 'manifest.json').write_text(json.dumps({
            'assignment': {'task': {'instruction': 'Pick the block'}, 'runs': []}}))
        (self.folder / 'ui-origin.json').write_text(json.dumps({
            'feishu': {'enabled': True, 'scenario': 'table', 'device': 'test'}}))
        scene = self.folder / 'ui-initial-scene'
        scene.mkdir()
        photo = scene / 'head_image.png'
        photo.write_bytes(b'original scene bytes')
        (scene / 'reference.json').write_text(json.dumps({
            'version': 1, 'evaluation_id': self.folder.name,
            'sha256': {'head_image': hashlib.sha256(photo.read_bytes()).hexdigest()}}))
        row = dict(self.store.get('eval-1'))
        row['intent'] = json.dumps({'outcomes': {
            'A': {'partial_success': 1}, 'B': {'partial_success': 0}},
            'preference': 'A', 'feedback': 'A succeeded'})
        def report():
            def send(payload):
                assert Path(payload['scene_left']).read_bytes() == b'original scene bytes'
                assert payload['instruction'] == 'Pick the block'
                assert payload['score_a'] == 100
                return self.receipt()
            reporting.submit(self.station, self.folder, row, send)
        context = multiprocessing.get_context('fork')
        with reporting.evaluation_lock(self.folder):
            child = context.Process(target=report)
            child.start()
            try:
                child.join(5)
                self.assertFalse(child.is_alive(), 'Feishu still waits for data export')
                self.assertEqual(child.exitcode, 0)
                self.assertEqual(reporting.status(self.folder)['status'], 'sent')
                value = reporting.apply_submission_status(
                    {'state': 'submitted', 'busy': True}, self.folder, True)
                self.assertTrue(value['busy'], 'Export must remain busy after Feishu succeeds')
                self.assertEqual(value['state'], 'submitted')
            finally:
                if child.is_alive():
                    child.terminate()
                child.join()

    def test_concurrent_reporters_send_once_and_retry_is_locked(self):
        context = multiprocessing.get_context('fork')
        sending, release = context.Event(), context.Event()
        calls = self.root / 'calls'
        def report():
            def send(_):
                with calls.open('a') as stream:
                    stream.write('send\n')
                sending.set()
                if not release.wait(5):
                    raise TimeoutError('test sender was not released')
                return self.receipt()
            with patch.object(reporting, 'entry', return_value={}), patch.object(reporting, 'cleanup'):
                reporting.submit(self.station, self.folder, self.store.get('eval-1'), send)
        first, second = context.Process(target=report), context.Process(target=report)
        children = []
        try:
            first.start(); children.append(first)
            self.assertTrue(sending.wait(5))
            with self.assertRaises(BlockingIOError):
                reporting.retry(self.folder, checked_missing=True)
            second.start(); children.append(second)
            release.set()
            for child in children:
                child.join(5)
                self.assertFalse(child.is_alive())
                self.assertEqual(child.exitcode, 0)
            self.assertEqual(calls.read_text(), 'send\n')
            self.assertEqual(reporting.status(self.folder)['status'], 'sent')
        finally:
            release.set()
            for child in children:
                if child.is_alive():
                    child.terminate()
                child.join()

    def test_retry_does_not_wait_for_export(self):
        reporting.write(self.folder, {'status': 'error'})
        with reporting.evaluation_lock(self.folder):
            reporting.retry(self.folder)
        self.assertEqual(reporting.status(self.folder)['status'], 'queued')

    def test_boolean_success_and_legacy_receipt_are_not_success(self):
        with patch.object(reporting, 'entry', return_value={}), patch.object(reporting, 'cleanup'):
            reporting.submit(self.station, self.folder, self.store.get('eval-1'), lambda _: True)
        self.assertEqual(self.projection()['state'], 'feishu_unknown')
        reporting.write(self.folder, {'status': 'sent'})
        self.assertEqual(self.projection()['state'], 'feishu_unknown')
        with self.assertRaises(ValueError):
            reporting.retry(self.folder)
        reporting.retry(self.folder, checked_missing=True)
        self.assertEqual(reporting.status(self.folder)['status'], 'queued')

    def test_timeout_after_dispatch_requires_explicit_missing_check(self):
        def timeout(_):
            print('[feishu] submitting: mock')
            raise TimeoutError('mock timeout')
        with patch.object(reporting, 'entry', return_value={}), patch.object(reporting, 'cleanup'):
            reporting.submit(self.station, self.folder, self.store.get('eval-1'), timeout)
        self.assertEqual(self.projection()['state'], 'feishu_unknown')
        with self.assertRaises(ValueError):
            reporting.retry(self.folder)
        self.assertEqual(self.store.get('eval-1')['state'], 'router_confirmed')

    def test_browser_success_text_is_authoritative(self):
        # The form's explicit success page is authoritative even when the
        # submit response is absent or has no record id.
        for kind in ('success', 'business_error', 'http_error', 'timeout', 'no_response'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as root:
                page = Mock()
                page.locator.return_value.inner_text.return_value = 'Submitted successfully'
                page.locator.return_value.filter.return_value.first = Mock()
                callbacks = {}
                page.on.side_effect = lambda event, callback: callbacks.update({event: callback})
                response = Mock(url=self.response['url'], status=200, request=SimpleNamespace(method='POST'))
                response.json.return_value = self.response['body']
                if kind == 'business_error': response.json.return_value = {'code': 99, 'data': {'record_id': 'rec_mock'}}
                if kind == 'http_error': response.status = 503
                def click(**kw):
                    if kind == 'timeout': raise TimeoutError('mock')
                    if kind != 'no_response': callbacks['response'](response)
                page.get_by_role.return_value.click.side_effect = click
                pw = Mock()
                pw.chromium.launch.return_value.new_context.return_value.new_page.return_value = page
                pw.chromium.executable_path = '/mock/chrome'
                context = Mock()
                context.__enter__ = Mock(return_value=pw)
                context.__exit__ = Mock(return_value=False)
                photo = Path(root) / 'photo.png'; photo.write_bytes(b'mock')
                cfg = {'feishu': {'enabled': True, 'form_url': 'https://example.invalid/form',
                       **{key: key for key in ('field_score_a','field_score_b','field_tester','field_prefer','field_device')}}}
                payload = dict(instruction='mock', feedback='mock', scenario='mock', score_a=1, score_b=2,
                               evaluator='mock', prefer='A', device='mock', scene_left=str(photo))
                with patch.dict('sys.modules', {'playwright': Mock(), 'playwright.sync_api': SimpleNamespace(sync_playwright=lambda: context)}):
                    if kind in ('success', 'business_error', 'http_error', 'no_response'):
                        result = sender.submit_feishu(payload, cfg, root=root)
                        self.assertTrue(sender.valid_receipt(result))
                        if kind == 'success':
                            sender.submit_feishu(payload, cfg, root=root)
                            page.get_by_role.return_value.click.assert_called_once()
                    else:
                        with self.assertRaises((RuntimeError, TimeoutError)):
                            sender.submit_feishu(payload, cfg, root=root)
                        self.assertFalse(list(Path(root).glob('logs/feishu-receipt-*')))


if __name__ == '__main__':
    unittest.main()

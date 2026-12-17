"""Portable native-notice consumers; fixtures never claim real hook trust."""
import json
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import native_notice as notice
import session_permissions as source

SOURCE = '11111111-1111-4111-8111-111111111111'
TURN = '22222222-2222-4222-8222-222222222222'


class NativeNoticeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.sessions = self.base / 'sessions'
        self.sessions.mkdir()
        self.path = self.sessions / 'rollout.jsonl'
        self.event = {'hook_event_name': 'PostToolUse', 'cwd': str(self.base),
                      'session_id': SOURCE, 'transcript_path': str(self.path)}
        patch = mock.patch.dict(os.environ, {'CODEX_HOME': str(self.base)})
        patch.start()
        self.addCleanup(patch.stop)

    def write(self, tokens=50, window=100, *, identity=SOURCE, extra=()):
        records = [{'type': 'session_meta', 'payload': {'id': identity, 'cwd': str(self.base)}},
                   # Context observation must not require or transfer full permissions.
                   {'type': 'turn_context', 'payload': {'sandbox_policy': {'type': 'read-only'}}},
                   {'type': 'event_msg', 'timestamp': datetime.now(timezone.utc).isoformat(),
                    'payload': {'type': 'token_count', 'info': {
                       'total_token_usage': {'total_tokens': 9999999},
                       'last_token_usage': {'total_tokens': tokens}, 'model_context_window': window}}},
                   *extra]
        self.path.write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8')

    def assert_unknown(self, event):
        # A tool callback must neither raise a UI warning nor inject a status
        # message on every call. On entry, distinguish unknown from low usage.
        self.assertEqual(notice.notice({**event, 'hook_event_name': 'PostToolUse'}), {})
        result = notice.notice({**event, 'hook_event_name': 'UserPromptSubmit'})
        self.assertNotIn('systemMessage', result)
        output = result['hookSpecificOutput']
        self.assertEqual(output['hookEventName'], 'UserPromptSubmit')
        context = output['additionalContext']
        self.assertIn(notice.POLICY, context)
        self.assertIn('未知', context)
        self.assertNotIn(notice.WARNING, context)
        self.assertNotIn('低于50%', context)
        self.assertNotIn(' tokens', context)

    def test_cold_start_until_first_count_and_after_idle(self):
        self.assert_unknown({**self.event, 'transcript_path': None})
        self.assert_unknown(self.event)  # host has not created the file yet
        self.path.touch()
        self.assert_unknown(self.event)
        self.write(50)
        header, turn, count = self.path.read_bytes().splitlines(keepends=True)
        self.path.write_bytes(header + turn)
        self.assert_unknown(self.event)
        with self.path.open('ab') as stream:
            stream.write(count)
        self.assertIn(notice.WARNING, notice.notice(self.event)['hookSpecificOutput']['additionalContext'])
        with mock.patch.object(source.time, 'time', return_value=time.time() + 301):
            self.assert_unknown(self.event)
        self.write(51)
        result = notice.notice(self.event)
        self.assertNotIn('systemMessage', result)
        self.assertIn('51 / 100 tokens', result['hookSpecificOutput']['additionalContext'])

    def current_request(self, tokens=50):
        self.event.update(turn_id=TURN, model='test-model')
        started = {'type': 'event_msg', 'payload': {'type': 'task_started',
                   'turn_id': TURN, 'model_context_window': 100}}
        turn = {'type': 'turn_context', 'payload': {
                'turn_id': TURN, 'model': 'test-model', 'cwd': str(self.base)}}
        request = {'type': 'token_usage_record', 'timestamp': datetime.now(timezone.utc).isoformat(),
                   'payload': {'thread_id': SOURCE, 'session_id': SOURCE, 'turn_id': TURN,
                               'model': 'test-model', 'usage': {'total_tokens': tokens},
                               'turn_token_usage': {'total_tokens': 800},
                               'thread_token_usage': {'total_tokens': 1200}}}
        return started, turn, request

    def test_tool_callback_precedes_token_count_and_rechecks_the_latest_request(self):
        started, turn, request = self.current_request()
        self.write()
        header = json.loads(self.path.read_bytes().splitlines()[0])
        # The first tool runs before there has been any token_count.
        records = [header, started, turn, request, {'type': 'event_msg', 'payload': {'type': 'item_completed'}}]
        self.path.write_text(''.join(json.dumps(r) + '\n' for r in records))
        result = notice.notice(self.event)
        self.assertNotIn('systemMessage', result)
        self.assertIn('50 / 100 tokens', result['hookSpecificOutput']['additionalContext'])
        with self.assertRaises(source.SourceError):
            source.read_source_snapshot(self.path, SOURCE, self.base)
        # Never combine a current numerator with the old turn's window, or
        # use cumulative turn/thread usage when the latest request is small.
        for prior, current in ((1, 51), (190, 49)):
            request['payload']['usage']['total_tokens'] = current
            self.write(prior, 200, extra=[started, turn, request])
            output = notice.notice({**self.event, 'hook_event_name': 'UserPromptSubmit'})
            context = output['hookSpecificOutput']['additionalContext']
            self.assertIn(f'{current} / 100 tokens', context)
            self.assertEqual(notice.WARNING in context, current >= 50)
            self.assertEqual(bool(notice.notice(self.event)), current >= 50)
        self.write(extra=[started, turn, request, {'type': 'event_msg',
                         'payload': {'type': 'token_count', 'info': None}}])
        self.assert_unknown(self.event)
        for end in ({'type': 'event_msg', 'payload': {'type': 'turn_aborted'}},
                    {'type': 'compacted'}, {'type': 'event_msg', 'payload': {'type': 'task_complete'}}):
            self.write(extra=[started, turn, request, end])
            self.assert_unknown(self.event)
        self.write(72, extra=[{'type': 'event_msg', 'payload': {'type': 'task_complete'}}, started])
        self.assertIn('72 / 100 tokens', notice.notice(self.event)['hookSpecificOutput']['additionalContext'])

    def test_unbound_or_invalid_immediate_usage_cannot_reuse_an_old_warning(self):
        started, turn, request = self.current_request()
        self.write(90, extra=[started, turn, request])
        for change in ({'turn_id': None}, {'turn_id': 'invalid'}, {'model': None}, {'model': 'other'}):
            with self.subTest(event=change):
                self.assert_unknown({**self.event, **change})
        for field, value in (('thread_id', TURN), ('session_id', TURN), ('turn_id', SOURCE),
                             ('model', 'other'), ('usage', None), ('usage', {'total_tokens': True}),
                             ('usage', {'total_tokens': -1}), ('usage', {'total_tokens': 10**400})):
            with self.subTest(field=field, value=value):
                bad = {**request, 'payload': {**request['payload'], field: value}}
                self.write(90, extra=[started, turn, request, bad])
                self.assert_unknown(self.event)
        for record, change in ((started, {'turn_id': SOURCE}), (started, {'model_context_window': 0}),
                               (turn, {'model': 'other'}), (turn, {'cwd': str(self.sessions)})):
            changed = {**record, 'payload': {**record['payload'], **change}}
            prefix = [changed, turn] if record is started else [started, changed]
            self.write(90, extra=[*prefix, request])
            self.assert_unknown(self.event)
        for age in (301, -7):
            stamp = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
            self.write(90, extra=[started, turn, {**request, 'timestamp': stamp}])
            self.assert_unknown(self.event)

    def test_bounded_tail_requires_a_same_turn_confirmed_window(self):
        started, turn, request = self.current_request(42)
        self.write(42, 100)
        confirmed = json.loads(self.path.read_bytes().splitlines()[-1])
        latest = {**request, 'timestamp': datetime.now(timezone.utc).isoformat(),
                  'payload': {**request['payload'], 'usage': {'total_tokens': 60}}}
        # The beginning of this turn can be outside the tail. A previous
        # token_count in isolation is not evidence for the current window.
        def observe_tail(*tail):
            self.write(extra=[started, turn, *tail])
            size = sum(map(len, self.path.read_bytes().splitlines(keepends=True)[-len(tail):]))
            with mock.patch.object(source, 'MAX_CONTEXT_TAIL_BYTES', size):
                return source.read_context_usage(self.path, SOURCE, self.base, turn_id=TURN, model='test-model')

        self.assertEqual(observe_tail(request, confirmed, latest),
                         {'lastRequestTokens': 60, 'modelContextWindow': 100})
        now = datetime.now(timezone.utc)
        for offset in (1, 550, -900):
            earlier = {**request, 'timestamp': (now + timedelta(seconds=offset - 1)).isoformat()}
            later = {**confirmed, 'timestamp': (now + timedelta(seconds=offset)).isoformat()}
            with self.subTest(window_confirmation_offset=offset):
                # A window can be old in a long turn, but must already have
                # been confirmed when the callback's latest usage was recorded.
                self.assertEqual(observe_tail(earlier, later, latest),
                                 None if offset > 0 else {'lastRequestTokens': 60, 'modelContextWindow': 100})
        self.assertIsNone(observe_tail(confirmed, request, latest))
        self.assertIsNone(observe_tail(confirmed, latest))
        self.assertIsNone(observe_tail(latest, confirmed, latest))
        foreign = {**request, 'payload': {**request['payload'], 'turn_id': SOURCE}}
        self.assertIsNone(observe_tail(foreign, confirmed, latest))
        gap = {'type': 'response_item', 'data': 'x' * (source.MAX_RECORD_BYTES + 1)}
        self.assertIsNone(observe_tail(request, confirmed, gap, latest))

    def test_last_request_threshold_and_latest_unknown(self):
        self.write(49)
        self.assertEqual(notice.notice(self.event), {})
        self.write(50)
        result = notice.notice(self.event)
        self.assertEqual(result['hookSpecificOutput']['hookEventName'], 'PostToolUse')
        self.assertIn('50%', result['hookSpecificOutput']['additionalContext'])
        self.assertIn('50 / 100 tokens', result['hookSpecificOutput']['additionalContext'])
        self.write(extra=[{'type': 'event_msg', 'payload': {'type': 'token_count', 'info': None}}])
        self.assert_unknown(self.event)
        for tokens, window in ((True, 100), (-1, 100), (50, 0), ('50', 100)):
            self.write(tokens, window)
            self.assert_unknown(self.event)

    def test_context_is_usage_only_and_does_not_authorize_permissions(self):
        self.write()
        self.assertEqual(source.read_context_usage(self.path, SOURCE, self.base),
                         {'lastRequestTokens': 50, 'modelContextWindow': 100})
        with self.assertRaises(source.SourceError):
            source.read_source_snapshot(self.path, SOURCE, self.base)
        before = {p: p.read_bytes() for p in self.base.rglob('*') if p.is_file()}
        notice.notice(self.event)
        notice.notice({'hook_event_name': 'UserPromptSubmit'})
        self.assertEqual({p: p.read_bytes() for p in self.base.rglob('*') if p.is_file()}, before)
        self.assertFalse((self.base / '.longtask').exists())

    def test_identity_and_outside_paths_are_unknown(self):
        self.write(identity='22222222-2222-4222-8222-222222222222')
        self.assert_unknown(self.event)
        self.write()
        for change in ({'cwd': str(self.sessions)}, {'session_id': 'bad'},
                       {'transcript_path': str(self.base / 'outside.jsonl')}):
            self.assert_unknown({**self.event, **change})

    def test_fresh_count_with_stale_file_time_still_warns(self):
        self.write()
        # Windows can retain the opening time while the host appends records.
        os.utime(self.path, (time.time() - 3600, time.time() - 3600))
        for name in ('PostToolUse', 'UserPromptSubmit'):
            with self.subTest(event=name):
                result = notice.notice({**self.event, 'hook_event_name': name})
                self.assertIn(notice.WARNING, result['hookSpecificOutput']['additionalContext'])

    def test_latest_count_timestamp_controls_freshness_without_fallback(self):
        now = float(int(time.time()))
        for age in (300, -5, 301, -6):
            self.write()
            records = [json.loads(line) for line in self.path.read_text().splitlines()]
            records[-1]['timestamp'] = datetime.fromtimestamp(now - age, timezone.utc).isoformat()
            self.path.write_text(''.join(json.dumps(r) + '\n' for r in records))
            with self.subTest(age=age), mock.patch.object(source.time, 'time', return_value=now):
                if -5 <= age <= 300:
                    result = notice.notice(self.event)
                    self.assertIn(notice.WARNING, result['hookSpecificOutput']['additionalContext'])
                else:
                    self.assert_unknown(self.event)
        # A fresh file or later unrelated event cannot refresh an old count.
        self.write()
        count = json.loads(self.path.read_text().splitlines()[-1])
        count['timestamp'] = datetime.fromtimestamp(now - 301, timezone.utc).isoformat()
        later = {'type': 'response_item', 'timestamp': datetime.now(timezone.utc).isoformat(),
                 'payload': {'type': 'message', 'role': 'user', 'content': [
                     {'type': 'input_text', 'text': json.dumps({**count, 'timestamp': datetime.now(timezone.utc).isoformat()})}]}}
        self.write(extra=[count, later])
        self.assert_unknown(self.event)
        for stamp in (None, '', True, 123, 'invalid', '2026-10-24T02:00:00', 'x' * 65):
            count['timestamp'] = stamp
            self.write(extra=[count])
            with self.subTest(timestamp=stamp):
                self.assert_unknown(self.event)
        # Explicit offsets denote the same instant; no local timezone guessing.
        count['timestamp'] = datetime.fromtimestamp(now, timezone.utc).isoformat().replace('+00:00', 'Z')
        self.write(extra=[count])
        self.assertIn(notice.WARNING, notice.notice(self.event)['hookSpecificOutput']['additionalContext'])
        count['timestamp'] = datetime.fromtimestamp(now, timezone(timedelta(hours=8))).isoformat()
        self.write(extra=[count])
        self.assertIn(notice.WARNING, notice.notice(self.event)['hookSpecificOutput']['additionalContext'])

    def test_limits_and_duplicate_json_are_diagnostic(self):
        self.write()
        for field, value in (('MAX_CONTEXT_TAIL_BYTES', 1), ('MAX_RECORD_BYTES', 2)):
            with mock.patch.object(source, field, value):
                self.assert_unknown(self.event)
        self.path.write_bytes(b'{"type":"session_meta","type":"event_msg"}\n')
        self.assert_unknown(self.event)

    def test_user_entry_rechecks_usage_and_retains_policy_when_unknown(self):
        self.event['hook_event_name'] = 'UserPromptSubmit'
        self.write(50)
        context = notice.notice(self.event)['hookSpecificOutput']['additionalContext']
        self.assertIn(notice.WARNING, context)
        self.assertIn(notice.POLICY, context)
        self.write(49)
        context = notice.notice(self.event)['hookSpecificOutput']['additionalContext']
        self.assertNotIn(notice.WARNING, context)
        self.assertIn(notice.POLICY, context)
        self.assertIn('49 / 100 tokens', context)
        self.assertNotIn('systemMessage', notice.notice(self.event))
        self.write(tokens=None)
        self.assert_unknown(self.event)

    def test_low_usage_and_missing_observation_never_request_threshold_handoff(self):
        # Regression: a fresh native continuation mistook entry policy for a
        # threshold warning around 133k / 828400 tokens and created another chat.
        self.event['hook_event_name'] = 'UserPromptSubmit'
        self.write(132858, 828400)
        result = notice.notice(self.event)
        context = result['hookSpecificOutput']['additionalContext']
        self.assertNotIn(notice.WARNING, context)
        self.assertIn('132858 / 828400 tokens', context)
        self.assertIn('16.0%', context)
        self.assertIn('不是用量预警', context)
        self.assertIn('继续当前任务', context)
        for event in ({**self.event, 'transcript_path': None}, self.event):
            self.write(tokens=None)
            result = notice.notice(event)
            context = result['hookSpecificOutput']['additionalContext']
            self.assertNotIn(notice.WARNING, context)
            self.assertIn('非阈值预警', context)
            self.assertIn('不得仅凭本诊断自动换窗', context)
        self.assertEqual(notice.notice({**self.event, 'hook_event_name': 'PostToolUse'}), {})

    def test_image_records_do_not_hide_later_usage_or_weaken_permissions(self):
        image = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                 'content': [{'type': 'input_image', 'image_url': 'x' * (source.MAX_RECORD_BYTES + 1)}]}}
        count = {'type': 'event_msg', 'timestamp': datetime.now(timezone.utc).isoformat(),
                 'payload': {'type': 'token_count', 'info': {
                 'last_token_usage': {'total_tokens': 75}, 'model_context_window': 100}}}
        self.write(extra=[image, count])
        self.assertIn(notice.WARNING, notice.notice(self.event)['hookSpecificOutput']['additionalContext'])
        with self.assertRaises(source.SourceError):
            source.read_source_snapshot(self.path, SOURCE, self.base)
        # Never fall back across a record too large to observe, including an
        # oversized token_count or an image appended after the last count.
        self.write(extra=[image])
        self.assert_unknown(self.event)
        self.write(extra=[{**count, 'padding': 'x' * (source.MAX_RECORD_BYTES + 1)}])
        self.assert_unknown(self.event)

    def test_bounded_tail_supports_large_files_and_skips_only_partial_first_line(self):
        self.write(75)
        meta, context, count = self.path.read_bytes().splitlines(keepends=True)
        # A valid JSON image larger than the strict permission record limit.
        with self.path.open('wb') as stream:
            stream.write(meta)
            stream.write(b'{"type":"response_item","payload":{"image":"')
            for _ in range(65):
                stream.write(b'x' * (1024 * 1024))
            stream.write(b'"}}\n')
            stream.write(count)
        self.assertGreater(self.path.stat().st_size, source.MAX_PERMISSION_RECORD_BYTES)
        with mock.patch.object(source, 'MAX_CONTEXT_TAIL_BYTES', 4096):
            self.assertEqual(source.read_context_usage(self.path, SOURCE, self.base)['lastRequestTokens'], 75)
        # A tail starting exactly at the count must preserve it.
        with mock.patch.object(source, 'MAX_CONTEXT_TAIL_BYTES', len(count)):
            self.assertEqual(source.read_context_usage(self.path, SOURCE, self.base)['lastRequestTokens'], 75)
        with mock.patch.object(source, 'MAX_CONTEXT_TAIL_BYTES', len(count) - 1):
            self.assertIsNone(source.read_context_usage(self.path, SOURCE, self.base))
        with self.assertRaises(source.SourceError):
            source.read_source_snapshot(self.path, SOURCE, self.base)
        with self.path.open('ab') as stream:
            stream.write(b'{"type":"event_msg"')
        self.assert_unknown(self.event)

    def test_hardlink_and_link_ancestors_are_rejected(self):
        self.write()
        alias = self.sessions / 'alias.jsonl'
        alias.hardlink_to(self.path)
        self.assert_unknown(self.event)
        alias.unlink()
        linked = self.sessions / 'linked'
        if os.name == 'nt':
            process = subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', str(linked), str(self.sessions)], capture_output=True)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.addCleanup(lambda: os.rmdir(linked))
        else:
            linked.symlink_to(self.sessions, target_is_directory=True)
        self.assert_unknown({**self.event, 'transcript_path': str(linked / self.path.name)})

    def test_cli_is_bounded_ascii_json_without_dispatch(self):
        self.write()
        valid = json.dumps(self.event).encode()
        large = json.dumps({**self.event, 'tool_response': 'x' * notice.MAX_EVENT}).encode()
        for raw in (valid, b'[]', b'{"x":1,"x":2}', b'{"hook_event_name":[]}', large):
            process = subprocess.run([sys.executable, str(ROOT / 'scripts/native_notice.py')], input=raw,
                                     capture_output=True, env=dict(os.environ, PYTHONUTF8='0', PYTHONIOENCODING='cp936'))
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertLess(len(process.stdout), 8192)
            result = json.loads(process.stdout)
            if raw == valid:
                self.assertIn(notice.WARNING, result['hookSpecificOutput']['additionalContext'])
            else:
                self.assertEqual(result, {})
            self.assertNotIn('systemMessage', result)
            self.assertNotIn('continue', result)
            self.assertNotIn(b'\r\n', process.stdout)
            process.stdout.decode('ascii')

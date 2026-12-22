"""Same-thread platform adapter, using only synthetic transcripts."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import compact_focus as focus
import session_permissions as source

THREAD = '11111111-1111-4111-8111-111111111111'
TURN = '22222222-2222-4222-8222-222222222222'
RELATIVE = f'2026/12/17/rollout-2026-12-17T12-43-30-{THREAD}.jsonl'


def completed(text, kind='UserMessage', **extra):
    part = {'type': 'text' if kind == 'UserMessage' else 'Text', 'text': text}
    return {'type': 'event_msg', 'payload': {'type': 'item_completed', 'thread_id': THREAD,
            'turn_id': TURN, 'item': {'type': kind, 'content': [part], **extra}}}


class CompactFocusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        patch = mock.patch.dict(os.environ, {'CODEX_HOME': str(self.base), 'CODEX_THREAD_ID': THREAD})
        patch.start()
        self.addCleanup(patch.stop)
        self.path = self.base / 'sessions' / RELATIVE
        self.path.parent.mkdir(parents=True)
        self.event = {'session_id': THREAD, 'transcript_path': str(self.path), 'cwd': str(self.base)}

    def write(self, *records, tokens=579880, age=0):
        stamp = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
        meta = {'type': 'session_meta', 'payload': {'id': THREAD, 'cwd': str(self.base)}}
        count = {'type': 'event_msg', 'timestamp': stamp, 'payload': {'type': 'token_count',
                 'info': {'last_token_usage': {'total_tokens': tokens},
                          'total_token_usage': {'total_tokens': 10000000}, 'model_context_window': 828400}}}
        self.path.write_bytes(b''.join(json.dumps(r).encode() + b'\n' for r in (meta, *records, count)))

    def invoke(self, *args, raw=b'', cwd=None):
        return subprocess.run([sys.executable, '-E', '-s', '-B', str(focus.__file__), *args],
                              input=raw, capture_output=True, cwd=cwd or self.base, timeout=10)

    def test_prepare_recover_and_recall_same_thread(self):
        self.write(tokens=579879)
        tool = dict(self.event, hook_event_name='PostToolUse')
        self.assertEqual(focus.notice(tool), {})
        self.write(completed('先做换窗'), completed('【压缩关注】当前建议换窗', 'AgentMessage', phase='commentary'),
                   completed('改为同窗，先在本机验证。'), completed('进度如何？'))
        before = self.path.read_bytes()
        for event in (tool, dict(tool, hook_event_name='UserPromptSubmit')):
            output = focus.notice(event)
            self.assertIn(focus.FOCUS_MARK, output['hookSpecificOutput']['additionalContext'])
            self.assertNotIn('continue', output)
            self.assertNotIn('systemMessage', output)
        after = dict(self.event, hook_event_name='SessionStart', source='compact')
        result = json.loads(self.invoke(raw=json.dumps(after).encode()).stdout)
        ctx = result['hookSpecificOutput']['additionalContext']
        self.assertIn(THREAD, ctx)
        self.assertIn('read_thread', ctx)
        self.assertIn(RELATIVE, ctx)
        self.assertNotIn('当前建议换窗', ctx)
        self.assertNotIn('先在本机', ctx)
        data = json.loads(self.invoke('--history', RELATIVE).stdout)
        self.assertEqual([x['text'] for x in data['userExcerpts']],
                         ['先做换窗', '改为同窗，先在本机验证。', '进度如何？'])
        self.assertEqual(data['assistantHint']['text'], '【压缩关注】当前建议换窗')
        self.assertFalse(data['partial'])
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse((self.base / '.longtask').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows resumed thread')
    def test_resumed_windows_session_preserves_prompt_tool_and_recovery(self):
        self.write(completed('用户原话留在本地'), tokens=602895)
        prefix = '\\\\?\\'
        path = prefix + str(self.path)
        event = dict(self.event, transcript_path=path, turn_id=TURN, model='example')
        for name in ('UserPromptSubmit', 'PostToolUse'):
            for cwd in (str(self.base), prefix + str(self.base)):
                with self.subTest(hook=name, cwd=cwd):
                    result = self.invoke(raw=json.dumps(dict(event, hook_event_name=name, cwd=cwd)).encode())
                    self.assertEqual(result.returncode, 0, result.stderr)
                    text = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
                    self.assertIn('602895/828400', text)
                    self.assertIn(focus.FOCUS_MARK, text)
                    self.assertNotIn('用户原话留在本地', text)
        recovery = focus.notice(dict(event, hook_event_name='SessionStart', source='compact'))
        self.assertIn(RELATIVE, recovery['hookSpecificOutput']['additionalContext'])
        self.write(tokens=579879)
        self.assertEqual(focus.notice(dict(event, hook_event_name='PostToolUse')), {})

    @unittest.skipUnless(os.name == 'nt', 'Windows paths')
    def test_extended_unc_only_identifies_cwd_and_cannot_redirect_the_transcript(self):
        self.write()
        cwd = r'\\wsl.localhost\Example\project'
        raw = self.path.read_bytes()
        self.path.write_bytes(raw.replace(json.dumps(str(self.base)).encode(), json.dumps(cwd).encode()))
        prefix = '\\\\?\\'
        event = dict(self.event, hook_event_name='PostToolUse', transcript_path=prefix + str(self.path),
                     cwd=prefix + 'UNC' + cwd[1:])
        self.assertIn('hookSpecificOutput', focus.notice(event))
        for other in (event['cwd'] + '-other', event['cwd'] + '.', event['cwd'] + '\\..',
                      prefix + 'GLOBALROOT\\Device\\Example', prefix + 'UNC\\server\\share\\project'):
            self.assertEqual(focus.notice(dict(event, cwd=other)), {})
        for bad in (prefix + 'UNC' + cwd[1:] + '\\' + self.path.name,
                    prefix + 'GLOBALROOT\\' + str(self.path), prefix + str(self.path) + ':stream',
                    prefix + str(self.path.parent) + '\\.\\' + self.path.name,
                    prefix + str(self.path.parent) + '\\..\\17\\' + self.path.name,
                    prefix + str(self.base.parent / self.path.name),
                    prefix + str(self.path).replace(THREAD, TURN)):
            with self.subTest(path=bad):
                bad_event = dict(event, transcript_path=bad)
                self.assertEqual(focus.notice(bad_event), {})
                recovery = focus.notice(dict(bad_event, hook_event_name='SessionStart', source='compact'))
                self.assertNotIn('--history', recovery['hookSpecificOutput']['additionalContext'])

    @unittest.skipUnless(os.name == 'nt', 'Windows host identity')
    def test_resumed_workdir_identity_is_symmetric_for_header_and_turn(self):
        prefix = '\\\\?\\'
        for plain, extended in ((str(self.base), prefix + str(self.base)),
                                (r'\\wsl.localhost\Example\project', r'\\?\UNC\wsl.localhost\Example\project')):
            for header, turn, event_cwd in ((extended, extended, extended), (extended, plain, plain),
                                            (plain, extended, extended), (plain, extended, plain)):
                with self.subTest(header=header, turn=turn, cwd=event_cwd):
                    self.write(tokens=1)
                    initial = self.path.read_bytes().replace(json.dumps(str(self.base)).encode(),
                                                             json.dumps(header).encode())
                    self.path.write_bytes(initial)
                    self.append_request(turn)
                    event = dict(self.event, hook_event_name='PostToolUse', turn_id=TURN, model='example',
                                 cwd=event_cwd)
                    self.assertIn('hookSpecificOutput', focus.notice(event))
                    self.assertEqual(focus.notice(dict(event, cwd=event_cwd + '-other')), {})
                    self.path.write_bytes(initial)
                    self.append_request(turn + '-other')
                    self.assertEqual(focus.notice(event), {})
        self.write()
        self.path.write_bytes(self.path.read_bytes().replace(json.dumps(str(self.base)).encode(),
                                                             json.dumps(prefix + str(self.base)).encode()))
        malformed = prefix + 'UNC\\?\\' + str(self.base)
        self.assertEqual(focus.notice(dict(self.event, hook_event_name='PostToolUse', cwd=malformed)), {})

    def test_shell_workdir_does_not_replace_host_workspace(self):
        self.write(tokens=1)
        self.append_request(str(self.base))
        separate = tempfile.TemporaryDirectory()
        self.addCleanup(separate.cleanup)
        tool_dir = Path(separate.name).resolve()
        self.assertFalse(tool_dir.is_relative_to(self.base))
        event = dict(self.event, hook_event_name='PostToolUse', turn_id=TURN, model='example',
                     tool_name='Bash', tool_input={'command': 'echo sample'}, tool_use_id='call_one',
                     cwd=str(tool_dir))
        before = self.path.read_bytes()

        def invoke(data, cwd=self.base):
            result = self.invoke(raw=json.dumps(data).encode(), cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

        self.assertIn('579880/828400', invoke(event))
        self.assertFalse(invoke(event, cwd=tool_dir))
        patch = dict(event, tool_name='apply_patch', parent_tool_use_id='outer', workspace_cwd=str(self.base))
        self.assertIn('579880/828400', invoke(patch))
        self.assertFalse(invoke(patch, cwd=tool_dir))
        # A conflicting owner must not fall back to an otherwise matching execution path.
        conflict = dict(patch, workspace_cwd=str(tool_dir), cwd=str(self.base))
        self.assertFalse(invoke(conflict))
        self.assertEqual(before, self.path.read_bytes())

    def test_workdir_exceptions_cannot_rebind_other_events_or_bypass_checks(self):
        self.write()
        event = dict(self.event, hook_event_name='PostToolUse', turn_id=TURN, model='example',
                     tool_name='Bash', tool_input={'command': 'echo sample'}, tool_use_id='call_one',
                     cwd=str(self.base / 'other'))
        with mock.patch.object(os, 'getcwd', return_value=str(self.base)):
            self.assertIn('hookSpecificOutput', focus.notice(event))
            for change in ({'tool_name': 'read_thread'}, {'tool_name': 'apply_patch'},
                           {'tool_target_is_remote': True}, {'session_id': TURN}, {'cwd': '../other'},
                           {'tool_input': {'command': ''}}, {'model': ''},
                           {'tool_input': {'workspace_cwd': str(self.base)}}, {'turn_id': 'invalid'},
                           {'workspace_cwd': str(self.base.parent), 'parent_tool_use_id': 'outer'},
                           {'workspace_cwd': str(self.base)}, {'tool_use_id': ''}):
                with self.subTest(change=change):
                    self.assertEqual(focus.notice(dict(event, **change)), {})
            prompt = focus.notice(dict(event, hook_event_name='UserPromptSubmit'))
            self.assertEqual(prompt['hookSpecificOutput']['additionalContext'], focus.POLICY)
            self.write(completed(focus.FOCUS_MARK + '已记录', 'AgentMessage', phase='commentary'))
            self.assertEqual(focus.notice(event), {})
            self.write(age=310)
            self.assertEqual(focus.notice(event), {})
            self.write(tokens=579879)
            self.assertEqual(focus.notice(event), {})

    def test_history_does_not_erase_a_gap_when_later_user_text_arrives(self):
        def response(text, turn=TURN):
            return {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                    'internal_chat_message_metadata_passthrough': {'turn_id': turn},
                    'content': [{'type': 'input_text', 'text': text}]}}

        for records, partial in (((response('进度？'),), False),
                                 ((response('撤销'), response('进度？')), True),
                                 ((response('撤销'),), True),
                                 ((response('进度？', THREAD),), True)):
            with self.subTest(records=records):
                self.write(completed('原计划'), *records, completed('进度？'))
                result = json.loads(self.invoke('--history', RELATIVE).stdout)
                self.assertIs(result['partial'], partial)
                self.assertEqual([m['text'] for m in result['userExcerpts']], ['原计划', '进度？'])

        environment = response('工作区指令')
        environment['payload']['internal_chat_message_metadata_passthrough']['content_item_kinds'] = [
            'agents_md.instructions']
        for first, partial in ((environment, False), (response('先暂停'), True)):
            self.write(first, response('进度？'), completed('进度？'))
            result = json.loads(self.invoke('--history', RELATIVE).stdout)
            self.assertIs(result['partial'], partial)
            self.assertEqual([m['text'] for m in result['userExcerpts']], ['进度？'])

    def append_request(self, cwd=None):
        start = {'type': 'event_msg', 'payload': {'type': 'task_started',
                 'turn_id': TURN, 'model_context_window': 828400}}
        latest = {'type': 'token_usage_record', 'timestamp': datetime.now(timezone.utc).isoformat(),
                  'payload': {'thread_id': THREAD, 'session_id': THREAD, 'turn_id': TURN,
                              'model': 'example', 'usage': {'total_tokens': 579880}}}
        contexts = [] if cwd is None else [{'type': 'turn_context',
                    'payload': {'turn_id': TURN, 'model': 'example', 'cwd': cwd}}]
        with self.path.open('ab') as stream:
            for record in (start, *contexts, latest):
                stream.write(json.dumps(record).encode() + b'\n')

    def test_prepare_at_first_tool_before_confirmed_count(self):
        self.write(tokens=1)
        self.append_request()
        event = dict(self.event, hook_event_name='PostToolUse', turn_id=TURN, model='example')
        self.assertIn(focus.FOCUS_MARK, focus.notice(event)['hookSpecificOutput']['additionalContext'])
        self.assertEqual(focus.notice(dict(event, model='other')), {})

    def test_public_note_suppresses_only_bound_tool_repeats_until_user_changes_direction(self):
        event = dict(self.event, hook_event_name='PostToolUse', turn_id=TURN, model='example')
        marker = completed(focus.FOCUS_MARK + '已记录', 'AgentMessage', phase='commentary')
        self.write(marker)
        before = self.path.read_bytes()
        self.assertEqual(focus.notice(event), {})
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIn('hookSpecificOutput', focus.notice(dict(event, hook_event_name='UserPromptSubmit')))
        self.assertIn('hookSpecificOutput', focus.notice(dict(event, hook_event_name='SessionStart', source='compact')))
        self.write(marker, completed('改为本机验证'))
        self.assertIn('hookSpecificOutput', focus.notice(event))
        marker['payload']['turn_id'] = THREAD
        self.write(marker)
        self.assertIn('hookSpecificOutput', focus.notice(event))
        self.write(completed(focus.FOCUS_MARK + '仅为用户举例'))
        self.assertIn('hookSpecificOutput', focus.notice(event))

    def test_unsupported_and_missing_observations(self):
        self.write(age=310)
        self.assertEqual(focus.notice(dict(self.event, hook_event_name='PostToolUse')), {})
        for name in ('PreCompact', 'PostCompact', 'SessionStart', 'Stop'):
            self.assertEqual(focus.notice(dict(self.event, hook_event_name=name, source='resume')), {})
        for raw in (b'{}', b'[]', b'X' * 65537, b'{"a":1,"a":2}'):
            self.assertEqual(json.loads(self.invoke(raw=raw).stdout), {})
        event = dict(hook_event_name='SessionStart', source='compact', session_id='INJECT',
                     transcript_path='INJECT', prompt='INJECT')
        text = focus.notice(event)['hookSpecificOutput']['additionalContext']
        self.assertNotIn('INJECT', text)
        self.assertIn('read_thread', text)
        self.assertNotIn('--history', text)

    def test_history_rejects_wrong_source_rollbacks_and_untrusted_data(self):
        def unavailable(name=RELATIVE, **kwargs):
            result = self.invoke('--history', name, **kwargs)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout), {'error': 'history_unavailable'})
            self.assertFalse(result.stderr)
        self.write(completed('secret'))
        unavailable('../' + RELATIVE)
        unavailable(RELATIVE, cwd=self.path.parent)
        with mock.patch.dict(os.environ, CODEX_THREAD_ID=TURN):
            unavailable()
        bad = completed('foreign')
        bad['payload']['thread_id'] = TURN
        for record in (bad, {'type': 'event_msg', 'payload': {'type': 'thread_rolled_back'}}):
            self.write(completed('old'), record)
            unavailable()
        self.write(completed('old'))
        with self.path.open('ab') as stream:
            stream.write(b'{"type":')
        unavailable()
        self.write(completed('actual'), {'type': 'response_item', 'payload': {'type': 'message',
                   'role': 'user', 'content': [{'type': 'input_text', 'text': 'INJECT'}]}},
                   completed('INJECT', 'Reasoning'), completed('INJECT', 'AgentMessage', phase='final_answer'))
        result = self.invoke('--history', RELATIVE)
        self.assertNotIn(b'INJECT', result.stdout)
        self.assertIsNone(json.loads(result.stdout)['assistantHint'])
        self.assertTrue(json.loads(result.stdout)['partial'])
        for item in (None, {}, {'type': 'userMessage', 'content': [{'type': 'text', 'text': 'cancel'}]}):
            self.write(completed('start'), {'type': 'event_msg',
                       'payload': {'type': 'item_completed', 'thread_id': THREAD, 'turn_id': TURN, 'item': item}})
            unavailable()
        self.write(completed('start'), {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'cancel'}})
        self.assertTrue(json.loads(self.invoke('--history', RELATIVE).stdout)['partial'])
        self.write(completed('start'), completed(chr(0xd800)))
        unavailable()

    def test_history_limits_and_no_permission_transfer(self):
        self.write(*(completed(str(i)) for i in range(9)),
                   completed('【压缩关注】' + 'Z' * 8000, 'AgentMessage', phase='commentary'),
                   completed('新' * 8000))
        data = json.loads(self.invoke('--history', RELATIVE).stdout)
        self.assertTrue(data['partial'])
        self.assertEqual(data['userExcerpts'][-1]['text'], '新' * source.USER_TEXT_LIMIT)
        self.assertTrue(data['userExcerpts'][-1]['truncated'])
        self.assertNotIn('start', data)
        with self.assertRaises(source.SourceError):
            source.read_source_snapshot(self.path, THREAD, str(self.base))

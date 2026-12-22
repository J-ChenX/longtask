"""供会话适配器和提前通知消费的有界宿主快照；不管理会话、授权或任务状态。"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import time
import uuid

MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_RECORD_BYTES = 2 * 1024 * 1024
MAX_PERMISSION_RECORD_BYTES = 64 * 1024 * 1024
MAX_SCAN_SECONDS = 5
MAX_CONTEXT_TAIL_BYTES = 8 * 1024 * 1024
USER_TEXT_LIMIT = 6000
USER_MESSAGE_LIMIT = 8
TRUNCATION_MARKER = "[truncated]"


class SourceError(Exception):
    """固定错误码；不得附带宿主内容、路径或配置。"""


def _decode(raw):
    def unique_pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    value = json.loads(raw, object_pairs_hook=unique_pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if not isinstance(value, dict):
        raise ValueError
    return value


def _open_source(path, sessions_root):
    """逐级 openat，拒绝目录及最终文件的链接，不在校验后重新按路径打开。"""
    path, sessions_root = Path(path), Path(sessions_root)
    if (not path.is_absolute() or not sessions_root.is_absolute()
            or '..' in path.parts or '..' in sessions_root.parts):
        raise SourceError("permission_source_unavailable")
    try:
        relative = path.relative_to(sessions_root)
    except ValueError:
        raise SourceError("permission_source_unavailable") from None
    if not relative.parts:
        raise SourceError("permission_source_unavailable")
    # The runtime backend pins each ancestor and rejects POSIX links / Windows
    # reparse points. Do not resolve and then reopen an ordinary path.
    import longtask_state as runtime
    directory = runtime.open_directory_path(path.parent, create=False)
    try:
        return runtime.fs.open(path.name, os.O_RDONLY | runtime.fs.O_NOFOLLOW |
                               runtime.fs.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)


def _policy(payload, source_thread_id, root, *, settings):
    if settings:
        if payload.get('thread_id') != source_thread_id:
            raise SourceError("permission_source_identity_mismatch")
        payload = payload.get('thread_settings')
    if not isinstance(payload, dict):
        raise SourceError("permission_source_record_invalid")
    if ('thread_id' in payload and payload['thread_id'] != source_thread_id
            or payload.get('cwd') != str(root)):
        raise SourceError("permission_source_identity_mismatch")
    profile = payload.get('active_permission_profile')
    if (payload.get('permission_profile') != {'type': 'disabled'}
            or not isinstance(profile, dict)
            or profile.get('id') != ':danger-full-access'
            or set(profile) - {'id', 'extends'}
            or profile.get('extends') is not None
            or (not settings and payload.get('sandbox_policy') != {'type': 'danger-full-access'})
            or (settings and 'sandbox_policy' in payload
                and payload['sandbox_policy'] != {'type': 'danger-full-access'})):
        raise SourceError("permission_source_policy_unsupported")
    approval, reviewer = payload.get('approval_policy'), payload.get('approvals_reviewer')
    if (not isinstance(approval, str) or approval not in {'never', 'on-request', 'untrusted'}
            or not isinstance(reviewer, str)
            or reviewer not in {'user', 'auto_review', 'guardian_subagent'}):
        raise SourceError("permission_source_policy_unsupported")
    return {'approvalPolicy': approval, 'approvalsReviewer': reviewer}


def _user_text(record):
    payload = record.get('payload')
    if (record.get('type') != 'response_item' or not isinstance(payload, dict)
            or payload.get('type') != 'message' or payload.get('role') != 'user'):
        return None
    content = payload.get('content')
    if not isinstance(content, list):
        return None
    pieces = [item['text'] for item in content
              if isinstance(item, dict) and item.get('type') == 'input_text'
              and isinstance(item.get('text'), str)]
    return '\n'.join(pieces) if pieces else None


def _bounded_messages(messages, total_count):
    truncated = total_count > len(messages) or sum(map(len, messages)) > USER_TEXT_LIMIT
    budget = USER_TEXT_LIMIT - (len(TRUNCATION_MARKER) if truncated else 0)
    result = []
    for message in reversed(messages):
        if budget <= 0:
            break
        fragment = message if len(message) <= budget else message[-budget:]
        result.append(fragment)
        budget -= len(fragment)
    result.reverse()
    if truncated:
        if result:
            result[0] = TRUNCATION_MARKER + result[0]
        else:
            result = [TRUNCATION_MARKER]
    return result


def read_source_snapshot(path, source_thread_id, root, *, sessions_root=None,
                         include_user_messages=False, include_context=False):
    """读取最新宿主记录；并非原子 live 权限，也不是可转移的用户批准。"""
    return _read_snapshot(path, source_thread_id, root, sessions_root=sessions_root,
                          include_user_messages=include_user_messages,
                          include_context=include_context)


def _counter(value):
    # Codex records signed 64-bit token counts. bool is not a token count.
    return value if type(value) is int and 0 <= value < 2**63 else None


class _ContextObservation:
    """Track the latest request, never a running total or a transferable permission."""

    def __init__(self, thread, root, turn_id, model, focus_marker=None, cwd_key=None):
        self.cwd_key = cwd_key
        self.focus_marker = focus_marker
        self.thread, self.root = thread, str(root)
        self.turn_id, self.model = turn_id, model
        try:
            self.bound = (isinstance(turn_id, str) and str(uuid.UUID(turn_id)) == turn_id
                          and isinstance(model, str) and bool(model.strip()))
        except ValueError:
            self.bound = False
        self.reset()

    def reset(self):
        self.focus_noted = False
        self.window = self.window_time = self.pending = self.usage = self.timestamp = None

    def matches_cwd(self, value):
        # Only the same-thread observer opts in. Never relax permission or history reads.
        return (self.cwd_key(value) if self.cwd_key else value) == self.root

    def _end_turn(self):
        self.focus_noted = False
        # Keep a completed token_count for the next prompt, never a provisional
        # reading or a denominator from a different turn.
        if self.pending is not None:
            self.usage = None
        self.window = self.window_time = self.pending = None

    def observe(self, record):
        kind, payload = record.get('type'), record.get('payload')
        data = payload if isinstance(payload, dict) else {}
        event = data.get('type') if kind == 'event_msg' else None
        if self.focus_marker and event == 'item_completed':
            item = data.get('item')
            if isinstance(item, dict):
                if item.get('type') == 'UserMessage':
                    self.focus_noted = False
                elif (self.bound and data.get('thread_id') == self.thread and data.get('turn_id') == self.turn_id
                      and item.get('type') == 'AgentMessage' and item.get('phase') == 'commentary'):
                    parts = item.get('content')
                    if (isinstance(parts, list) and parts and isinstance(parts[0], dict)
                            and parts[0].get('type') == 'Text' and isinstance(parts[0].get('text'), str)
                            and parts[0]['text'].startswith(self.focus_marker)):
                        self.focus_noted = True
        elif event in ('user_message', 'thread_rolled_back'):
            self.focus_noted = False
        if event == 'task_started':
            self._end_turn()
            if self.bound and data.get('turn_id') == self.turn_id:
                self.window = _counter(data.get('model_context_window'))
                self.window_time = _context_timestamp(record.get('timestamp'))
                if 'timestamp' in record and self.window_time is None:
                    self.window = None
        elif event in ('task_complete', 'turn_aborted'):
            self._end_turn()
        elif kind == 'compacted' or event == 'context_compacted':
            self.reset()
        elif kind == 'turn_context':
            if (data.get('turn_id') != self.turn_id or data.get('model') != self.model
                    or not self.matches_cwd(data.get('cwd'))):
                self._end_turn()
        elif kind == 'token_usage_record':
            # Codex can emit this before PostToolUse and token_count only
            # after the hook returns. Even an invalid newer record supersedes
            # the previous observation, so it cannot revive an older warning.
            self.usage = self.pending = None
            self.timestamp = _context_timestamp(record.get('timestamp'))
            if (not self.bound or data.get('thread_id') != self.thread
                    or data.get('session_id') != self.thread
                    or data.get('turn_id') != self.turn_id or data.get('model') != self.model):
                self.window = self.window_time = None
                return
            usage = data.get('usage')
            self.pending = _counter(usage.get('total_tokens')) if isinstance(usage, dict) else None
            # The window can predate a long request, but cannot come from
            # a confirmation timestamped after that request.
            if (self.window and self.pending is not None and self.timestamp is not None
                    and (self.window_time is None or self.window_time <= self.timestamp)):
                self.usage = {'lastRequestTokens': self.pending, 'modelContextWindow': self.window}
        elif event == 'token_count':
            timestamp = _context_timestamp(record.get('timestamp'))
            info = data.get('info')
            info = info if isinstance(info, dict) else {}
            usage = info.get('last_token_usage')
            tokens = _counter(usage.get('total_tokens')) if isinstance(usage, dict) else None
            window = _counter(info.get('model_context_window'))
            # A long turn can start before the bounded tail. Recover its window
            # only from a confirmed pair for this exact turn and model.
            if (self.pending is not None and self.pending == tokens
                    and self.timestamp is not None and timestamp is not None
                    and self.timestamp <= timestamp):
                self.window, self.window_time = window, timestamp
            elif window != self.window:
                self.window = self.window_time = None
            self.pending, self.timestamp = None, timestamp
            self.usage = ({'lastRequestTokens': tokens, 'modelContextWindow': window}
                          if tokens is not None and window else None)


def read_context_usage(path, source_thread_id, root, *, sessions_root=None, turn_id=None, model=None,
                       focus_marker=None, cwd_key=None):
    """只观察来源头部及有界尾部。即时记录须绑定事件 turn_id 和 model，旧 token_count 自带窗口。"""
    descriptor = None
    try:
        if (not isinstance(source_thread_id, str)
                or str(uuid.UUID(source_thread_id)) != source_thread_id):
            raise SourceError('permission_source_identity_mismatch')
        root = Path(cwd_key(root) if cwd_key else root)
        if not root.is_absolute() or '..' in root.parts:
            raise SourceError('permission_source_identity_mismatch')
        if sessions_root is None:
            sessions_root = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'sessions'
        deadline = time.monotonic() + MAX_SCAN_SECONDS
        descriptor = _open_source(path, sessions_root)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise SourceError('permission_source_unavailable')
        if not before.st_size:
            raise SourceError('permission_source_record_invalid')
        with os.fdopen(descriptor, 'rb') as stream:
            descriptor = None
            raw = stream.readline(min(MAX_RECORD_BYTES + 1, before.st_size))
            if len(raw) > MAX_RECORD_BYTES:
                raise SourceError('permission_source_limit_exceeded')
            if not raw.endswith(b'\n'):
                raise SourceError('permission_source_record_invalid')
            meta = _decode(raw)
            payload = meta.get('payload')
            observation = _ContextObservation(source_thread_id, root, turn_id, model, focus_marker, cwd_key)
            if (meta.get('type') != 'session_meta' or not isinstance(payload, dict)
                    or payload.get('id') != source_thread_id or not observation.matches_cwd(payload.get('cwd'))):
                raise SourceError('permission_source_identity_mismatch')
            head_end = stream.tell()
            start = max(head_end, before.st_size - MAX_CONTEXT_TAIL_BYTES)
            skip_first = False
            if start > head_end:
                stream.seek(start - 1)
                skip_first = stream.read(1) != b'\n'
            stream.seek(start)
            remaining = before.st_size - start
            while remaining:
                # Drain large image records in bounded chunks. An unobserved
                # record invalidates both the earlier count and window binding.
                oversized = False
                while True:
                    if time.monotonic() > deadline:
                        raise SourceError('permission_source_limit_exceeded')
                    raw = stream.readline(min(MAX_RECORD_BYTES + 1, remaining))
                    remaining -= len(raw)
                    if len(raw) > MAX_RECORD_BYTES:
                        oversized = True
                    if not raw or (not raw.endswith(b'\n') and not remaining):
                        raise SourceError('permission_source_record_invalid')
                    if raw.endswith(b'\n'):
                        break
                    oversized = True
                if skip_first or oversized:
                    observation.reset()
                    skip_first = False
                    continue
                record = _decode(raw)
                if record.get('type') == 'session_meta':
                    raise SourceError('permission_source_identity_mismatch')
                observation.observe(record)
            after = os.fstat(stream.fileno())
            if (after.st_nlink != 1 or after.st_size < before.st_size
                    or (after.st_size == before.st_size
                        and (after.st_mtime_ns, after.st_ctime_ns)
                        != (before.st_mtime_ns, before.st_ctime_ns))):
                raise SourceError('permission_source_unavailable')
        if time.monotonic() > deadline:
            raise SourceError('permission_source_limit_exceeded')
        # Windows may keep LastWriteTime at the time the host opened the file.
        # A fresh unrelated append must not revive an old token observation.
        if observation.timestamp is None or not -5 <= time.time() - observation.timestamp <= 300:
            return None
        if focus_marker and observation.focus_noted and observation.usage:
            return dict(observation.usage, focusNoted=True)
        return observation.usage
    except SourceError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, RuntimeError, RecursionError, AttributeError):
        raise SourceError('permission_source_unavailable') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _context_timestamp(value):
    """Only a timezone-aware host record dates this usage observation."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp.timestamp() if timestamp.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def read_history(path, source_thread_id, root, collector):
    """Current-thread tool only. No permission data or authority is returned."""
    return _read_snapshot(path, source_thread_id, root, history=collector)


def _read_snapshot(path, source_thread_id, root, *, sessions_root=None,
                   include_user_messages=False, include_context=False, history=None):
    descriptor = None
    try:
        try:
            if (not isinstance(source_thread_id, str)
                    or str(uuid.UUID(source_thread_id)) != source_thread_id):
                raise ValueError
        except (ValueError, AttributeError):
            raise SourceError("permission_source_identity_mismatch") from None
        root = Path(root)
        if not root.is_absolute() or '..' in root.parts:
            raise SourceError("permission_source_identity_mismatch")
        if sessions_root is None:
            sessions_root = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'sessions'
        deadline = time.monotonic() + MAX_SCAN_SECONDS
        descriptor = _open_source(path, sessions_root)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise SourceError("permission_source_unavailable")
        if before.st_size > MAX_FILE_BYTES:
            raise SourceError("permission_source_limit_exceeded")
        if not before.st_size:
            raise SourceError("permission_source_record_invalid")
        identity_seen = False
        latest = None
        context_usage = None
        messages = deque(maxlen=USER_MESSAGE_LIMIT)
        user_count = 0
        remaining = before.st_size
        with os.fdopen(descriptor, 'rb') as stream:
            descriptor = None
            while remaining:
                if time.monotonic() > deadline:
                    raise SourceError("permission_source_limit_exceeded")
                raw = stream.readline(min(MAX_PERMISSION_RECORD_BYTES + 1, remaining))
                remaining -= len(raw)
                if len(raw) > MAX_PERMISSION_RECORD_BYTES:
                    raise SourceError("permission_source_limit_exceeded")
                if not raw or not raw.endswith(b'\n'):
                    raise SourceError("permission_source_record_invalid")
                record = _decode(raw)
                kind, payload = record.get('type'), record.get('payload')
                if kind == 'session_meta':
                    if (identity_seen or not isinstance(payload, dict)
                            or payload.get('id') != source_thread_id
                            or payload.get('cwd') != str(root)):
                        raise SourceError("permission_source_identity_mismatch")
                    identity_seen = True
                elif not identity_seen:
                    raise SourceError("permission_source_identity_mismatch")
                if history is not None:
                    if kind == 'event_msg':
                        history.observe(payload)
                    elif kind == 'response_item':
                        history.observe_response(payload)
                    continue
                if kind == 'turn_context':
                    latest = (payload, False)
                elif (kind == 'event_msg' and isinstance(payload, dict)
                      and payload.get('type') == 'thread_settings_applied'):
                    latest = (payload, True)
                if (include_context and kind == 'event_msg' and isinstance(payload, dict)
                        and payload.get('type') == 'token_count'):
                    context_usage = None
                    info = payload.get('info')
                    if isinstance(info, dict):
                        usage = info.get('last_token_usage')
                        window = info.get('model_context_window')
                        tokens = usage.get('total_tokens') if isinstance(usage, dict) else None
                        if (type(tokens) is int and type(window) is int
                                and tokens >= 0 and window > 0):
                            context_usage = {'lastRequestTokens': tokens, 'modelContextWindow': window}
                        else:
                            context_usage = None
                if include_user_messages:
                    message = _user_text(record)
                    if message is not None:
                        messages.append(message)
                        user_count += 1
            after = os.fstat(stream.fileno())
            if (after.st_nlink != 1 or after.st_size < before.st_size
                    or (after.st_size == before.st_size
                        and (after.st_mtime_ns, after.st_ctime_ns)
                        != (before.st_mtime_ns, before.st_ctime_ns))):
                raise SourceError("permission_source_unavailable")
        if time.monotonic() > deadline:
            raise SourceError("permission_source_limit_exceeded")
        if not identity_seen:
            raise SourceError("permission_source_record_invalid")
        if history is not None:
            return history.result()
        if latest is None:
            raise SourceError("permission_source_record_invalid")
        policy = _policy(latest[0], source_thread_id, root, settings=latest[1])
        result = {'start': {**policy, 'permissions': ':danger-full-access'},
                  'expected': {**policy, 'sandbox': {'type': 'dangerFullAccess'},
                               'activePermissionProfile': {'id': ':danger-full-access'}},
                  'sourceThreadId': source_thread_id, 'observation': 'host_recorded_snapshot'}
        if include_user_messages:
            result['userMessages'] = _bounded_messages(messages, user_count)
            result['historyTruncated'] = (user_count > len(messages)
                                          or sum(map(len, messages)) > USER_TEXT_LIMIT)
        if include_context:
            result['contextUsage'] = context_usage
        return result
    except SourceError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, RuntimeError, RecursionError):
        raise SourceError("permission_source_unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)

#!/usr/bin/env python3
"""Read-only Codex compaction bridge; no dispatch, checkpoint writes or authority.

Consumer: bundled PreCompact / SessionStart(compact) command hooks.
The sole workflow contract is references/平台适配器.md#内置压缩信号桥.
Metadata only locates state; the model must run the normal fresh recovery query.
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 14):
    raise SystemExit('longtask hooks require Python 3.14+')

import json
import os
from pathlib import Path
import re
import stat

import longtask_state as runtime

MAX_EVENT_BYTES = 65536
MAX_STATE_BYTES = 16 * 1024 * 1024
MAX_OUTPUT_BYTES = 8192
IDENTITY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}')


class HookError(Exception):
    pass


def fingerprint(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink,
            value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def checkpoint(root):
    """Bounded no-follow read; never compute a fresh product/evidence verdict."""
    directory = root / '.longtask'
    if not os.path.lexists(directory):
        return None
    if os.name != 'nt' and (not hasattr(os, 'O_NOFOLLOW') or os.open not in os.supports_dir_fd):
        raise HookError('safe_read_unavailable')
    runtime.check_runtime_directory(directory)
    parent = runtime.open_directory_path(directory, create=False)
    try:
        for marker in ('.initializing.json', '.finishing.json', '.retiring.json'):
            try:
                runtime.fs.stat(marker, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise HookError('checkpoint_operation_interrupted')
        try:
            descriptor = runtime.fs.open('state.json', os.O_RDONLY | runtime.fs.O_NOFOLLOW |
                                         runtime.fs.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return None
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise HookError('unsafe_checkpoint')
            if before.st_size > MAX_STATE_BYTES:
                raise HookError('checkpoint_too_large')
            with os.fdopen(descriptor, 'rb', closefd=False) as stream:
                raw = stream.read(MAX_STATE_BYTES + 1)
            current_parent = runtime.open_directory_path(directory, create=False)
            try:
                named_directory = os.fstat(current_parent)
            finally:
                os.close(current_parent)
            opened_directory = os.fstat(parent)
            if (len(raw) > MAX_STATE_BYTES or len(raw) != before.st_size
                    or fingerprint(before) != fingerprint(os.fstat(descriptor))
                    or fingerprint(before) != fingerprint(runtime.fs.stat('state.json', dir_fd=parent, follow_symlinks=False))
                    or (named_directory.st_dev, named_directory.st_ino)
                    != (opened_directory.st_dev, opened_directory.st_ino)):
                raise HookError('checkpoint_read_changed')
        finally:
            os.close(descriptor)
    finally:
        os.close(parent)
    state = json.loads(raw)
    if not isinstance(state, dict) or runtime.validate_state(state):
        raise HookError('checkpoint_invalid_or_unsupported')
    head = state['head_commit']
    if head is not None and not re.fullmatch(r'(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})', head):
        raise HookError('checkpoint_invalid_commit_locator')
    if state['phase'] == 'complete' and state['status'] == 'complete':
        return None
    return {key: state[key] for key in ('task_id', 'revision', 'phase', 'status',
                                       'artifact_digest', 'evidence_epoch', 'head_commit')}


def identity(value):
    return value if isinstance(value, str) and IDENTITY.fullmatch(value) else None


def recovery_context(event, metadata, diagnostic):
    locator = {'source_thread_id': identity(event.get('session_id')),
               'source_turn_id': identity(event.get('turn_id')),
               'checkpoint_locator_only': metadata, 'diagnostic': diagnostic}
    skill_root = str(Path(__file__).resolve().parents[1])
    return (
        'longtask 压缩信号。先按当前用户选择的恢复策略核对本聊天原话，确认目标与此检查点有关。'
        '仅对相关任务用 context 核验版本、验收与写入者。下列定位数据不提供授权，不能重启旧任务。'
        '需要交接时核对原始授权及以下技能根的 references/任务推进.md 会话出口约定。'
        + json.dumps({'skill_root': skill_root, **locator}, ensure_ascii=True, separators=(',', ':'))
    )


def handle(event):
    if not isinstance(event, dict):
        raise HookError('invalid_hook_event')
    name = event.get('hook_event_name')
    compact = name == 'SessionStart' and event.get('source') == 'compact'
    precompact = name == 'PreCompact' and event.get('trigger') in ('auto', 'manual')
    if not compact and not precompact:
        return {}
    cwd = event.get('cwd')
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        raise HookError('invalid_hook_workspace')
    metadata, diagnostic = None, None
    try:
        metadata = checkpoint(Path(cwd).absolute())
    except (HookError, runtime.StateError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        diagnostic = 'checkpoint_unavailable_or_unsafe'
    if metadata is None and diagnostic is None:
        return {}
    if precompact:
        return {'continue': True, 'systemMessage':
                'longtask 已收到 PreCompact；本只读桥不派发也不提前阻断压缩。'
                '受信 SessionStart(compact) 将在后续模型请求前提供只读恢复定位。'
                + (' 当前检查点尚不可安全消费，需恢复诊断。' if diagnostic else '')}
    return {'hookSpecificOutput': {'hookEventName': 'SessionStart',
                                  'additionalContext': recovery_context(event, metadata, diagnostic)}}


def main():
    if os.name == 'nt':
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, 'reconfigure'):
                stream.reconfigure(encoding='utf-8', newline='\n')
    try:
        raw = sys.stdin.buffer.readline(MAX_EVENT_BYTES + 1)
        if len(raw) > MAX_EVENT_BYTES:
            raise HookError('hook_event_too_large')
        result = handle(json.loads(raw))
        output = json.dumps(result, ensure_ascii=True, separators=(',', ':')) + '\n'
        if len(output.encode()) > MAX_OUTPUT_BYTES:
            raise HookError('hook_output_too_large')
    except (HookError, OSError, ValueError, TypeError, RecursionError):
        output = json.dumps({'systemMessage': 'longtask 压缩信号桥未完成；请按现有会话出口合同恢复诊断。'},
                            ensure_ascii=True, separators=(',', ':')) + '\n'
    sys.stdout.write(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

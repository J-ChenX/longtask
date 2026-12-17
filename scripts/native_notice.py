#!/usr/bin/env python3
"""Opt-in early continuity notice for native host tools; never dispatches chats.

Consumer / installation contract: references/全局接续.md. Ships with the complete
plugin; default hooks do not enable it. Permission snapshots and token observation
share the bounded reader, while context-only reads convey no authority.
"""
from __future__ import annotations

import json
import sys

from session_permissions import SourceError, _decode, read_context_usage

MAX_EVENT = 65536
POLICY = (
    '全局接续常驻策略（不是用量预警，不要求现在交接）。'
    '本钩子仅供用户明确选择全局禁压缩与自动接续后登记；先核对该选择及原始授权来源。'
    '已有原目标内创建接续聊天和发送必要指令的授权继续有效，不扩大业务权限。'
    '未收到可信阈值预警时继续当前任务；不得把本策略、普通用户输入或用量观测不可用当成已达到阈值。'
    '交接流程只在可信用量预警或用户明确要求接续时适用。'
    '本策略不派发、不阻止压缩；禁压缩门和接管能力分别核验。'
)
WARNING = (
    '全局接续提前预警：宿主记录的最近请求用量已达到上下文窗口的50%。'
    '这不是实时精确剩余量，后续工具输出还会增加占用。现在只做最近安全出口的有界收尾，'
    '不再开启大包或批量读取。仍有未完成工作时，按已有授权用当前宿主原生工具建立全新接续聊天，'
    '常规任务使用轻量核心结果和原聊天定位，活动longtask任务消费唯一检查点完整合同。'
    '仅传目标、核心结果、必要定位、剩余验收与授权来源，保留未提交改动和失败/未运行检查。'
    '停止旧范围及后台写入，确认真实接收ID、基线核对及下一具体动作后结束旧会话实施。'
    '保存材料或创建回执不等于接管；缺少工具、归属不匹配或接管未确认时明确报告，未知结果不重复创建。'
    '可立即完成的小任务直接收尾。'
)
UNKNOWN = (
    '全局接续用量未知（非阈值预警）：{reason}。不能据此判断预算安全或已达阈值，'
    '不得仅凭本诊断自动换窗。'
)


def notice(event):
    """Read-only hook response; no receipts, checkpoint or transport access."""
    name = event.get('hook_event_name') if isinstance(event, dict) else None
    if name not in ('UserPromptSubmit', 'PostToolUse'):
        return {}

    # A new turn can precede the first token_count, or follow a long pause.
    # Missing observations belong to the model's entry context, never the UI.
    path = event.get('transcript_path')
    usage = None
    reason = '宿主尚未提供会话路径'
    try:
        if path:
            usage = read_context_usage(path, event.get('session_id'), event.get('cwd'),
                                       turn_id=event.get('turn_id'), model=event.get('model'))
            reason = '暂无有效的近期计数'
    except (SourceError, OSError, ValueError, TypeError, RuntimeError):
        reason = '无法读取或核验会话来源'

    # Recheck on entry as well: hosted tools need not emit PostToolUse.
    if usage is not None and usage['lastRequestTokens'] * 2 >= usage['modelContextWindow']:
        context = WARNING + '阈值依据：' + _usage_text(usage) + '。'
    elif name == 'PostToolUse':
        return {}
    elif usage is None:
        context = UNKNOWN.format(reason=reason)
    else:
        context = '全局接续用量观察：' + _usage_text(usage) + '，低于50%预警阈值，继续当前任务。'
    if name == 'UserPromptSubmit':
        context += POLICY
    return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': context}}


def _usage_text(usage):
    tokens, window = usage['lastRequestTokens'], usage['modelContextWindow']
    # Counts describe the last observed request, never precise remaining budget.
    return f'最近请求 {tokens} / {window} tokens（{tokens / window:.1%}）'


def main():
    try:
        raw = sys.stdin.buffer.readline(MAX_EVENT + 1)
        if len(raw) > MAX_EVENT:
            raise ValueError('event_too_large')
        result = notice(_decode(raw))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        # No validated event name to attach context to. Never echo input.
        result = {}
    # ASCII JSON survives native Windows legacy stdout encodings.
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=True).encode('ascii') + b'\n')


if __name__ == '__main__':
    main()

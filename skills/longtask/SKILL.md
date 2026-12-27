---
name: longtask
description: 编排跨会话任务与分包交付，核验总目标、已有检查点或跨包证据。普通问答、小改动和仅针对局部代码的审查无需启用。
license: MIT
compatibility: Designed for Codex. Requires Python 3.14+; install the complete longtask plugin.
metadata:
  version: "5.1.0"
---

# Longtask 入口

公开入口只有 `$longtask`。按[根技能](../../SKILL.md)判断本次是否需要持久化、审查或协作。已加载且有效就复用。脚本和参考均相对于插件根，不在此目录重复路由或查询。

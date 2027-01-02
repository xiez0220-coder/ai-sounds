## 变更摘要

<!-- 简要说明本次 PR 解决了什么问题、做了哪些改动 -->

- 

## 关联 Issue

<!-- 如适用，填写 Closes #123 或 Refs #123 -->

## 变更类型

- [ ] 功能新增（feat）
- [ ] 缺陷修复（fix）
- [ ] 重构或性能优化（refactor / perf）
- [ ] 文档或社区模板（docs / chore）
- [ ] 测试或 CI 改进（test / ci）

## 本地验证记录

```text
# 粘贴主要检查命令的结果摘要（ruff / pytest / node --test / Windows 本机实测）
```

## 提交前检查清单

- [ ] 已在本地通过 `python -B -m ruff check .` 与 `python -B -m ruff format --check .`
- [ ] 已在本地通过 `python -B -m pytest -q -p no:cacheprovider`
- [ ] 已在本地通过 `node --test tests/assessment.mjs tests/audio_bus.cjs tests/echo.cjs tests/echo_replay.cjs`
- [ ] 已确认未提交私有音色（`.breeze`）、模型权重、音频样本、密钥/令牌或个人硬编码路径
- [ ] 已确认未削弱安全与本地化边界（`127.0.0.1` 仅本机监听、`RTCPeerConnection({ iceServers: [] })`、私有目录 NTFS ACL）
- [ ] 已在 Windows 本机复验本次改动涉及的脚本或功能（如适用）

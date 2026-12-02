# 基线验证与限制

2026-12-02从实际candidate目录读取源码；与11月27日公开快照相比，5个已有文件变化：ui/eval_gui.html、ui/feishu_reporting.py、ui/station.js、ui/tests/test_feishu_confirmation.py、ui/tests/test_polling.cjs。没有为建库修改现场运行代码。

- Windows UI Python测试：28通过、10个subtests通过；2个fork并发测试受Windows无fork限制失败。
- Linux原现场同版本飞书确认单元测试：11项全部通过，包括上述2个并发测试；使用临时目录和模拟发送，没有发送真实飞书消息。
- UI JavaScript轮询测试：通过（从ui目录运行 `node --test tests/test_polling.cjs`）。
- 271个Python文件AST解析通过；JSON及21个YAML/JSON配置模板解析通过。初始采集清单的文件SHA256全部匹配；不转换原文件换行符。
- 常见API令牌、私钥和带凭据URL扫描未发现命中；配置敏感字段只保留占位符和env引用。扫描是发布检查，不能代替后续提交的人工审查。
- 完整文件SHA见RELEASE-MANIFEST.json；远端Git验证结果见仓库外发布核验收据及最终交付说明。

初次Windows测试曾因独立测试环境缺requests而不能收集；改用本机既有依赖后获得上述结果。初次JS测试工作目录错误，改为ui目录后通过。未修改源测试以掩盖环境问题。

本次未重新运行全量Client/Policy测试、设备测试、视频解码或整机重装演练。源码快照不等于整机已可仅凭Git恢复；运行还需要文档列明的私有凭据、现场数据库、模型与独立环境。对完整恢复流程的验收应在隔离环境和明确设备授权下进行。

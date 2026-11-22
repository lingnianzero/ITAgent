# 当前 Reviewer 配置全链路复测

问题与此前全链路一致。当前配置：同一deepseek-flash、Reviewer thinking=none、Reviewer max_tokens=4096、单次60秒、总调用上限12。

## 结果

- 生成阶段4次：搜索、完整读取、查询VPN服务、提交候选；耗时1.824/0.888/4.218/12.348秒。
- 总耗时28.296秒。
- Reviewer阶段在参数/绑定调用时返回TypeError，没有完成真实审查；最终grounding为review_fallback_extractive。
- 没有得到approve/revise/clarify，不能将本次作为审查准确性测试。

与此前完整材料测试相比，等待时间减少的原因是Reviewer没有实际执行完成，不能称为Reviewer变快或质量提高。下一步应定位当前DeepSeek专用参数与LangChain `bind_tools` 的适配错误，修复后再复测。


## 后续根因纠正

已从实际计时脚本提取Model包装类，本地复现：
`TypeError: Model.bind_tools() got an unexpected keyword argument 'extra_body'`。
`/tmp/itagent-full-chain-reviewer-current.py`第21行只接收schemas，
而reviewer.py调用bind_tools传入extra_body；因此是测试包装器签名不兼容，真实SDK尚未被调用。
此前“LangChain/DeepSeek参数适配失败”的归因撤回。
临时包装器已改为接收**kwargs并原样转发，假模型检查通过。
实际SDK MockTransport契约tests/test_model_options.py的4项也通过。
没有付费模型调用，没有修改生产代码或.env；旧失败耗时仍保留，不视为成功复测。


## 修复后真实重跑

测试包装器已接受并原样转发**kwargs。可复现版本写入scripts/diagnose-full-chain.py，
另加test_diagnostic_wrapper.py验证Reviewer的extra_body被转发，避免临时脚本再次丢参数。
同问题12次上限、同模型；Reviewer当前none/4096。生成4次后真正进入Reviewer：
首次审查3.933秒判clarify，指出模拟operational不能证明用户真实服务正常；
主Agent修订7.193秒，将相关结论明确改成条件式；第二次审查4.932秒approve。
共7次请求，生成累计16.882秒、审查累计8.865秒，总墙钟39.421秒。
最终grounding=reviewed_contextual_steps，未回退原文；未查询设备/工单，未建单。

人工核对发现最终建议仍有“复核设备确为E102”的错误对象表述（E102是错误码），Reviewer未指出。
因此本次证明真实调用、反馈修订和复审放行链路可运行，不能将一次approve等同完全可靠。
与旧193.2秒超时回退、142.387秒两次revise回退相比，本次更快且完成放行，
但参数模式/契约均有变化且输出随机，不能把提升全部归因于包装器修复。
旧28.296秒是本地测试错误提前终止，不能与本次39.421秒当性能退步比较。
原始记录var/full-chain-reviewer-fixed-wrapper.json，脱敏时序见full-chain-fixed-wrapper.json。

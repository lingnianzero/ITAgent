# 事实字段来源与未知值保护

日期：2026-11-22。本轮针对E102被写成设备标识的复现错误，新增事实契约、保守来源账本和提交检查。

## 实现

Answer新增facts，每项包含field/value/status/source。覆盖device_id、error_code、os、client_version、product、attempted_step；
状态user_confirmed/tool_observed/knowledge_assertion/unknown/conflicting。unknown/conflicting不允许有已解析的具体值。
模型自报user_confirmed并不代表可信；程序会核对原始用户输入。device_id只接受“设备编号/标识/ID是/为/:值”等显式结构，
不会从“新设备E102”邻接词确认设备编号。标有报错/错误码/提示的E102才可成为用户错误码；歧义保留未知。
系统/客户端版本使用窄规则提取。product/attempted_step仅支持用户原文包含的值，不支持同义推理。
这些都是当前合成场景规则，不是通用自然语言理解；合法但非支持格式可能需要用户明确表述。

get_my_devices实际成功结果可产生tool_observed，不可标成用户确认。手册描述的是规则，不能作为当前用户设备/版本的取值来源。
用户和观察的不同具体值产生conflicting，value为null；不能强行挑一个已确认值提交。设备工具有多个设备时目前也会保守标记多值，
未实现选择具体本次设备的对话闭环。知识断言暂不用于具体环境赋值，相关状态保留契约但提交会拒绝。

提交前验证facts来源，另外扫描answer/action里已知的设备-E数字码赋值模式：无显式用户设备ID或实际设备观察时，
“设备标识E102”“复核设备确为E102”等返回FACT_DEVICE_ID_UNSUPPORTED，即使facts为空也不会绕过。
明确“新设备报错E102”的描述允许。并不是禁止所有E开头设备编号；若用户明确“设备编号为E102”则允许。
此文本规则有漏检/误拒边界，不能覆盖任意同义表达或所有未知字段的自由文本赋值。

步骤新增可选required_facts，若模型声明该动作依赖字段且账本仍unknown/conflicting，返回FACT_REQUIREMENT_UNRESOLVED。
依赖是否填写仍由模型负责，程序尚不能理解任意动作的所有前提。未知事实不得自动补齐，但本层不自动生成完整澄清问答。
最终结果增加程序fact_state，Reviewer输入增加application_fact_state，与候选facts分开提供，并提醒核对具体值而非仅核对字段清单。

## 验证

新增tests/test_facts.py，覆盖未知值非法赋值、明确错误码与歧义设备、显式E102设备编号、假用户/工具来源、手册不证明用户事实、
用户工具冲突、已观察值不得冒充用户确认、失败工具不写观察、自由文本复现、真实ask修正反馈、Reviewer事实来源输入、重复字段和已尝试动作。

真实同问题none/4096审查、主Agent原配置、12次额度复测：66.217秒，12次请求耗尽，无最终答案。
期间发生多次无效JSON/提交schema错误与一次FACT_SOURCE_NOT_CONFIRMED反馈，没有把该次作为成功修复或质量提升。
进入过一次审查，但未完成修订后的有效交付；不宣称审查或任务成功率改善。
本轮提交schema更严格，可能增加模型返工，生成预算和格式适应仍需改进。

硬规则证明的是来源存在与字段归属，不证明用户说法为真实事实、模型已理解业务，或整个自由文本没有未知值捏造。
没有按错误样例修改手册，也没有仅改用户问题消除歧义。模型、密钥、检索索引、工单执行权限未变。


2026-11-22：[程序事实编号引用](fact-references.md)替代生成者重填facts来源。
当前提交fact_refs/clarification_fields，程序维护catalog和值/来源/未知状态，旧事实列表仅作历史记录。

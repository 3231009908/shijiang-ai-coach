# Judge User Template

以下是一次试讲的完整材料。请按 system 中的量规与校准锚独立评分，输出 judge_output JSON。

**再次提醒工作顺序**：先完成知识扫描、互动扫描、作业四槽检查，填好 `pre_checks`，再给 `A_scores`。

## 会话信息

课题：{{topic}}
时长：{{duration_min}} 分钟
片段模式：{{fragment_mode}}（true 表示未检出开场，缺失环节不做惩罚）

## 环节切分

{{stage_segments_table}}

## 声学统计

仅作侧证，**不得直接换算成分数**。填充词次数不参与 A4 评分。

发声占比 {{speech_ratio}}｜语速 {{cpm}} 字/分（有效：{{cpm_valid}}）
≥3 秒停顿 {{long_pause_3s_n}} 次｜最长静默 {{max_silence_s}} 秒｜低置信句 {{low_conf_n}} 处
高频填充词：{{filler_lines}}

## 用户事件

{{user_events_lines}}

## 参照知识点

仅用于核对知识点是否覆盖，**禁止按措辞相似度评分**。可能为空。

{{knowledge_points_lines}}

## 转写全文

格式为 `[起-止] 文本`；低置信句以 `〔存疑〕` 标注——引用存疑句做知识判定时须置 `needs_audio_review=true`，措辞用"转写显示"。

{{transcript_lines}}

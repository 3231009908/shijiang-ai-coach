# engine/acoustic
`parse_tg.py` 负责解析 FireRedASR TextGrid，并生成确定性的语速、停顿、
低置信片段、口头语和查重指纹指标。

```powershell
python -m engine.acoustic.parse_tg <file-or-directory> --out <output-directory>
```
迁移时保持指纹口径不变（查重依赖）；新增：环节切分后剔除"其他"段再统计B层（修订#7）。
待实现：VAD级停顿分布、语速稳定性CV（预留）。

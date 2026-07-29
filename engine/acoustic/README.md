# engine/acoustic
迁移目标：`deliver/scripts/parse_tg.py` → 本目录（手册§7）。
迁移时保持指纹口径不变（查重依赖）；新增：环节切分后剔除"其他"段再统计B层（修订#7）。
待实现：VAD级停顿分布、语速稳定性CV（预留）。

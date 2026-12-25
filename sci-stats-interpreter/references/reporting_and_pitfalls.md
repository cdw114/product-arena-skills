# 结果解读与异常三分法
1. $p<\alpha$ 须配原量纲效应量与 95% CI，非因果证明；$p\ge\alpha$ 非零效应/等效证明。
2. 95% CI 为参数精度区间，区分逐项 CI 与同族 Bonferroni 同时 CI；秩检验比较分布，形状不同时不作中位数差解读。
3. **异常三分法**：`missing_materials`（缺失/脏值/删失/残缺配对）；`cannot_determine`（未注明单位/疑似哨兵/冲突重复/`>50%` 缺失或零方差阻断/$\text{VIF}>5$/敏感性分歧）；`execution_failures`（读源失败/坏库坏视图/SQL 拦截/渲染失败）。
